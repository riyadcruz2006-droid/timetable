import csv
import logging
import smtplib
from datetime import date as date_type, time as time_type
from collections import defaultdict

from django.conf import settings
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.mail import send_mail
from django.core.validators import validate_email
from django.db import transaction
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render

from timetable_ga import (
    GAConfig,
    Gene,
    Room as GARoom,
    Slot,
    Teacher as GATeacher,
    make_candidate_assignments,
    run_genetic_algorithm,
)

from .models import (
    CustomUser,
    SaturdayScheduleOverride,
    Teacher,
    TeacherSubstitution,
    TimetablePeriod,
    TimetableSettings,
)
from .forms import LoginForm

logger = logging.getLogger(__name__)
SATURDAY_HALF_DAY_END = time_type(12, 30)


def _minutes_since_midnight(value):
    return value.hour * 60 + value.minute


def _minute_to_time(value):
    return time_type(hour=value // 60, minute=value % 60)


def _build_period_times(
    school_start,
    school_end,
    short_break_start,
    short_break_end,
    lunch_start,
    lunch_end,
    period_count,
    period_duration_minutes=None,
    afternoon_break_start=None,
    afternoon_break_end=None,
    skip_lunch=False,
):
    if not (
        school_start < short_break_start < short_break_end
        <= lunch_start < lunch_end < school_end
    ):
        raise ValueError("Breaks must be inside school hours and must not overlap.")

    breaks = [(short_break_start, short_break_end)]
    if not skip_lunch:
        breaks.append((lunch_start, lunch_end))
    periods_per_segment = None
    if (afternoon_break_start is None) != (afternoon_break_end is None):
        raise ValueError("Enter both afternoon break start and end times.")
    if afternoon_break_start is not None:
        if not lunch_end < afternoon_break_start < afternoon_break_end < school_end:
            raise ValueError(
                "The afternoon break must follow lunch and end before school ends."
            )
        if period_count != 8:
            raise ValueError("The four-block schedule requires exactly 8 periods.")
        breaks.append((afternoon_break_start, afternoon_break_end))
        periods_per_segment = (
            [2, 4, 2] if skip_lunch else [2, 2, 2, 2]
        )

    if period_duration_minutes is not None:
        return _allocate_fixed_duration_period_times(
            school_start,
            school_end,
            breaks,
            period_count,
            period_duration_minutes,
            periods_per_segment,
        )
    return _allocate_period_times(
        school_start,
        school_end,
        breaks,
        period_count,
        periods_per_segment,
    )


def _allocate_period_times(
    school_start,
    school_end,
    breaks,
    period_count,
    periods_per_segment=None,
):
    school_start_minutes = _minutes_since_midnight(school_start)
    school_end_minutes = _minutes_since_midnight(school_end)
    segments = []
    cursor = school_start_minutes

    for break_start, break_end in breaks:
        start = _minutes_since_midnight(break_start)
        end = _minutes_since_midnight(break_end)
        if start >= school_end_minutes:
            continue
        if start < cursor:
            raise ValueError("Scheduled breaks must not overlap.")
        if end > school_end_minutes:
            segments.append((cursor, start))
            cursor = school_end_minutes
            break
        segments.append((cursor, start))
        cursor = end

    if cursor < school_end_minutes:
        segments.append((cursor, school_end_minutes))
    durations = [end - start for start, end in segments]
    total_minutes = sum(durations)
    if total_minutes < period_count:
        raise ValueError("School hours do not contain enough teaching time.")

    if periods_per_segment is None:
        ideal_counts = [
            period_count * duration / total_minutes for duration in durations
        ]
        period_counts = [int(count) for count in ideal_counts]
        remaining = period_count - sum(period_counts)
        remainder_order = sorted(
            range(len(segments)),
            key=lambda index: ideal_counts[index] - period_counts[index],
            reverse=True,
        )
        for index in remainder_order[:remaining]:
            period_counts[index] += 1
    else:
        if (
            len(periods_per_segment) != len(segments)
            or sum(periods_per_segment) != period_count
        ):
            raise ValueError("The period blocks do not match the school schedule.")
        if any(
            count > duration
            for count, duration in zip(periods_per_segment, durations)
        ):
            raise ValueError(
                "Each two-period block needs enough time before its break."
            )
        period_counts = periods_per_segment

    period_times = []
    for (segment_start, _), segment_duration, count in zip(
        segments,
        durations,
        period_counts,
    ):
        if not count:
            continue
        minutes_per_period, extra_minutes = divmod(segment_duration, count)
        cursor = segment_start
        for period_index in range(count):
            duration = minutes_per_period + (1 if period_index < extra_minutes else 0)
            period_times.append(
                (_minute_to_time(cursor), _minute_to_time(cursor + duration))
            )
            cursor += duration

    return period_times


def _allocate_fixed_duration_period_times(
    school_start,
    school_end,
    breaks,
    period_count,
    period_duration_minutes,
    periods_per_segment=None,
):
    duration = period_duration_minutes
    if duration <= 0:
        raise ValueError("Period duration must be greater than zero.")

    segments = []
    cursor = _minutes_since_midnight(school_start)
    for break_start, break_end in breaks:
        start = _minutes_since_midnight(break_start)
        end = _minutes_since_midnight(break_end)
        segments.append((cursor, start))
        cursor = end
    segments.append((cursor, _minutes_since_midnight(school_end)))

    segment_lengths = [end - start for start, end in segments]
    capacities = [length // duration for length in segment_lengths]
    if sum(capacities) < period_count:
        raise ValueError(
            f"{period_count} periods of {duration} minutes do not fit "
            "within the school day and break times."
        )

    if periods_per_segment is None:
        total_teaching_minutes = sum(segment_lengths)
        ideal_counts = [
            period_count * length / total_teaching_minutes
            for length in segment_lengths
        ]
        period_counts = [
            min(int(ideal), capacity)
            for ideal, capacity in zip(ideal_counts, capacities)
        ]
        remaining = period_count - sum(period_counts)
        while remaining:
            available_segments = [
                index for index, capacity in enumerate(capacities)
                if period_counts[index] < capacity
            ]
            index = max(
                available_segments,
                key=lambda item: ideal_counts[item] - period_counts[item],
            )
            period_counts[index] += 1
            remaining -= 1
    else:
        if (
            len(periods_per_segment) != len(segments)
            or sum(periods_per_segment) != period_count
        ):
            raise ValueError("The period blocks do not match the school schedule.")
        if any(
            count > capacity
            for count, capacity in zip(periods_per_segment, capacities)
        ):
            raise ValueError(
                "Each two-period block must fit between its scheduled breaks."
            )
        period_counts = periods_per_segment

    period_times = []
    for (segment_start, _), count in zip(segments, period_counts):
        cursor = segment_start
        for _ in range(count):
            period_times.append((
                _minute_to_time(cursor),
                _minute_to_time(cursor + duration),
            ))
            cursor += duration
    return period_times


def _settings_period_times(timetable_settings, saturday=False):
    return _build_period_times(
        timetable_settings.school_start,
        timetable_settings.school_end,
        timetable_settings.short_break_start,
        timetable_settings.short_break_end,
        timetable_settings.lunch_start,
        timetable_settings.lunch_end,
        timetable_settings.periods_per_day,
        timetable_settings.period_duration_minutes,
        timetable_settings.afternoon_break_start,
        timetable_settings.afternoon_break_end,
        skip_lunch=saturday,
    )


def _settings_for_class(class_name, section):
    class_number = class_name.replace('Class ', '', 1)
    for timetable_settings in TimetableSettings.objects.order_by('-created_at'):
        if (
            class_number in timetable_settings.classes.split(',')
            and section in timetable_settings.sections.split(',')
        ):
            return timetable_settings
    return None


def _saturday_cutoff_for_settings(timetable_settings):
    if timetable_settings and timetable_settings.saturday_end:
        return timetable_settings.saturday_end
    return SATURDAY_HALF_DAY_END


def _configured_period_slots(timetable_settings, day='Monday'):
    if timetable_settings is None:
        return []
    period_times = _settings_period_times(
        timetable_settings,
        saturday=(day == 'Saturday'),
    )
    return [
        (period_number, start_time, end_time)
        for period_number, (start_time, end_time) in enumerate(period_times, start=1)
    ]


def _saturday_is_full_day(parsed_date, class_name, section):
    if parsed_date is None or parsed_date.weekday() != 5:
        return False
    return SaturdayScheduleOverride.objects.filter(
        date=parsed_date,
        class_name=class_name,
        section=section,
        is_full_day=True,
    ).exists()


def _daily_period_rows(class_name, section, day, parsed_date=None):
    timetable_settings = _settings_for_class(class_name, section)
    if (
        day == 'Saturday'
        and timetable_settings is not None
        and timetable_settings.working_days != 6
    ):
        return []
    saturday_cutoff = _saturday_cutoff_for_settings(timetable_settings)

    periods_by_number = {
        period.period: period
        for period in TimetablePeriod.objects.filter(
            class_name=class_name,
            section=section,
            day=day,
        ).select_related('teacher')
    }
    if timetable_settings is None:
        slots = [
            (period.period, period.start_time, period.end_time)
            for period in periods_by_number.values()
        ]
    else:
        slots = _configured_period_slots(timetable_settings, day)

    full_day_saturday = _saturday_is_full_day(parsed_date, class_name, section)
    substitutions = {}
    if parsed_date:
        substitutions = {
            substitution.period: substitution
            for substitution in TeacherSubstitution.objects.filter(
                date=parsed_date,
                class_name=class_name,
                section=section,
            ).select_related('absent_teacher', 'substitute_teacher')
        }

    rows = []
    for period_number, configured_start, configured_end in slots:
        period = periods_by_number.get(period_number)
        use_configured_time = day == 'Saturday' and timetable_settings is not None
        start_time = (
            configured_start
            if use_configured_time
            else period.start_time if period and period.start_time else configured_start
        )
        end_time = (
            configured_end
            if use_configured_time
            else period.end_time if period and period.end_time else configured_end
        )
        if (
            day == 'Saturday'
            and not full_day_saturday
            and (end_time is None or end_time > saturday_cutoff)
        ):
            continue
        rows.append({
            'period': period_number,
            'subject': period.subject if period else 'Not assigned',
            'teacher': period.teacher if period else None,
            'start_time': start_time,
            'end_time': end_time,
            'is_assigned': period is not None,
            'substitution': substitutions.get(period_number),
        })
    return rows


def _build_teacher_assignment_seed(genes):
    genes_by_slot = defaultdict(list)
    for gene_index, gene in enumerate(genes):
        candidate_slots = {candidate.slot_id for candidate in gene.candidates}
        if len(candidate_slots) != 1:
            return None, next(iter(candidate_slots), None)
        genes_by_slot[next(iter(candidate_slots))].append(gene_index)

    chromosome = [0] * len(genes)
    for slot_id, gene_indices in genes_by_slot.items():
        teacher_owners = {}

        def assign_teacher(gene_index, seen_teachers):
            for candidate_index, candidate in enumerate(genes[gene_index].candidates):
                teacher_id = candidate.teacher_id
                if candidate.slot_id != slot_id or teacher_id in seen_teachers:
                    continue
                seen_teachers.add(teacher_id)
                previous = teacher_owners.get(teacher_id)
                if previous is None or assign_teacher(previous[0], seen_teachers):
                    teacher_owners[teacher_id] = (gene_index, candidate_index)
                    return True
            return False

        for gene_index in sorted(
            gene_indices,
            key=lambda index: len(genes[index].candidates),
        ):
            if not assign_teacher(gene_index, set()):
                return None, slot_id

        for gene_index, candidate_index in teacher_owners.values():
            chromosome[gene_index] = candidate_index

    return chromosome, None


def login_view(request):
    form = LoginForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        email_id = form.cleaned_data['email'].strip()
        username = form.cleaned_data['username'].strip()
        password = form.cleaned_data['password']
        role = form.cleaned_data['role']
        user = authenticate(request, username=username, password=password)

        if user is None or user.role != role:
            form.add_error(None, 'Invalid username, password or role.')
        else:
            registered_email = (user.email or '').strip()
            if (
                email_id
                and registered_email
                and email_id.casefold() != registered_email.casefold()
            ):
                form.add_error(
                    'email',
                    'Enter the email address registered to this account.',
                )
            else:
                login(request, user)
                request.session['principal_email'] = (
                    email_id
                    or registered_email
                    or settings.EMAIL_HOST_USER.strip()
                    or settings.DEFAULT_FROM_EMAIL.strip()
                )
                return redirect('dashboard')

    return render(request, 'login.html', {'form': form})


def _register_user(request, role, template_name):
    error = ""
    if request.method == "POST":
        full_name = request.POST.get("full_name", "").strip()
        username = request.POST.get("username", "").strip()
        email = request.POST.get("email", "").strip()
        password = request.POST.get("password", "")
        confirm_password = request.POST.get("confirm_password", "")

        if password != confirm_password:
            error = "Passwords do not match."
        elif CustomUser.objects.filter(username=username).exists():
            error = "Username already exists."
        elif CustomUser.objects.filter(email=email).exists():
            error = "Email is already registered."
        else:
            try:
                validate_password(password)
                CustomUser.objects.create_user(
                    username=username,
                    email=email,
                    first_name=full_name,
                    password=password,
                    role=role,
                )
                return redirect('login')
            except ValidationError as validation_error:
                error = " ".join(validation_error.messages)

    return render(request, template_name, {'error': error})


def principal_register(request):
    return _register_user(request, 'PRINCIPAL', 'principal_register.html')


def vice_principal_register(request):
    return _register_user(request, 'VICE_PRINCIPAL', 'vice_principal_register.html')


@login_required
def dashboard(request):
    return render(request, 'dashboard.html', {
        'username': request.user.username,
        'full_name': request.user.first_name,
        'role': request.user.get_role_display(),
    })


@login_required
def logout_view(request):
    logout(request)
    return redirect('login')


@login_required
def teacher_management(request):
    if request.user.role not in ['PRINCIPAL', 'VICE_PRINCIPAL']:
        return redirect('dashboard')

    error = ""
    if request.method == "POST":
        teacher_id = request.POST.get("teacher_id", "").strip()
        full_name = request.POST.get("full_name", "").strip()
        email = request.POST.get("email", "").strip()
        phone = request.POST.get("phone", "").strip()
        subjects = request.POST.get("subjects", "").strip()
        class_name = request.POST.get("class_name", "").strip()
        section = request.POST.get("section", "").strip()

        if not all([full_name, email, phone, subjects]):
            error = "Please fill in all required fields."
        elif teacher_id and Teacher.objects.filter(teacher_id=teacher_id).exists():
            error = "Teacher ID already exists."
        elif Teacher.objects.filter(email=email).exists():
            error = "Email address already exists."
        else:
            Teacher.objects.create(
                teacher_id=teacher_id or None,
                full_name=full_name,
                email=email,
                phone=phone,
                subjects=subjects,
                class_name=class_name,
                section=section,
            )
            return redirect('teacher_management')

    return render(request, 'teacher_management.html', {
        'teachers': Teacher.objects.all().order_by('full_name'),
        'error': error,
    })


@login_required
def edit_teacher(request, teacher_pk):
    if request.user.role not in ['PRINCIPAL', 'VICE_PRINCIPAL']:
        return redirect('dashboard')

    teacher = get_object_or_404(Teacher, pk=teacher_pk)
    error = ""
    if request.method == "POST":
        teacher_id = request.POST.get("teacher_id", "").strip()
        full_name = request.POST.get("full_name", "").strip()
        email = request.POST.get("email", "").strip()
        phone = request.POST.get("phone", "").strip()
        subjects = request.POST.get("subjects", "").strip()
        class_name = request.POST.get("class_name", "").strip()
        section = request.POST.get("section", "").strip()

        if not all([full_name, email, phone, subjects]):
            error = "Please fill in all required fields."
        elif teacher_id and Teacher.objects.filter(
            teacher_id=teacher_id
        ).exclude(pk=teacher.pk).exists():
            error = "Teacher ID already exists."
        elif Teacher.objects.filter(email=email).exclude(pk=teacher.pk).exists():
            error = "Email address already exists."
        else:
            teacher.teacher_id = teacher_id or None
            teacher.full_name = full_name
            teacher.email = email
            teacher.phone = phone
            teacher.subjects = subjects
            teacher.class_name = class_name
            teacher.section = section
            teacher.save()
            return redirect('teacher_management')

    return render(request, 'edit_teacher.html', {'teacher': teacher, 'error': error})


@login_required
def delete_teacher(request, teacher_pk):
    if request.user.role not in ['PRINCIPAL', 'VICE_PRINCIPAL']:
        return redirect('dashboard')
    if request.method == "POST":
        get_object_or_404(Teacher, pk=teacher_pk).delete()
    return redirect('teacher_management')


@login_required
def create_timetable(request):
    if request.user.role not in ['PRINCIPAL', 'VICE_PRINCIPAL']:
        return redirect('dashboard')

    error = ""
    success = ""
    saturday_end_value = request.POST.get(
        'saturday_end',
        SATURDAY_HALF_DAY_END.strftime('%H:%M'),
    )
    period_duration_value = request.POST.get('period_duration_minutes', '')
    if request.method == "POST":
        school_start = request.POST.get("school_start", "")
        school_end = request.POST.get("school_end", "")
        working_days = request.POST.get("working_days", "")
        periods = request.POST.get("periods", "")
        saturday_end_raw = request.POST.get(
            "saturday_end",
            SATURDAY_HALF_DAY_END.strftime("%H:%M"),
        )
        try:
            saturday_end_time = time_type.fromisoformat(saturday_end_raw)
        except ValueError:
            saturday_end_time = None
        short_break_start = request.POST.get("short_break_start", "")
        short_break_end = request.POST.get("short_break_end", "")
        lunch_start = request.POST.get("lunch_start", "")
        lunch_end = request.POST.get("lunch_end", "")
        afternoon_break_start = request.POST.get("afternoon_break_start", "")
        afternoon_break_end = request.POST.get("afternoon_break_end", "")
        selected_classes = request.POST.getlist("classes")
        sections = request.POST.get("sections", "").strip()

        raw_times = [
            school_start,
            school_end,
            short_break_start,
            short_break_end,
            lunch_start,
            lunch_end,
            afternoon_break_start,
            afternoon_break_end,
        ]
        parsed_times = [None] * 8
        try:
            parsed_times = [time_type.fromisoformat(value) for value in raw_times]
        except ValueError:
            parsed_times = [None] * 8
        (
            school_start_time,
            school_end_time,
            short_break_start_time,
            short_break_end_time,
            lunch_start_time,
            lunch_end_time,
            afternoon_break_start_time,
            afternoon_break_end_time,
        ) = parsed_times

        if not all(raw_times):
            error = "Please fill in all the timetable details."
        elif not selected_classes or not sections:
            error = "Please select classes and enter sections."
        elif not all(parsed_times):
            error = "Please enter valid timetable times."
        elif school_start_time >= school_end_time:
            error = "School ending time must be after starting time."
        elif short_break_start_time >= short_break_end_time:
            error = "Please enter valid short break timings."
        elif lunch_start_time >= lunch_end_time:
            error = "Please enter valid lunch timings."
        elif not (
            school_start_time < short_break_start_time
            < short_break_end_time <= lunch_start_time
            < lunch_end_time < afternoon_break_start_time
            < afternoon_break_end_time < school_end_time
        ):
            error = (
                "The morning break, lunch, and afternoon break must be inside "
                "school hours, in that order, and must not overlap."
            )
        elif working_days not in {"5", "6"}:
            error = "Select Monday-Friday or Monday-Saturday."
        elif periods != "8":
            error = "This timetable uses exactly 8 periods in four blocks of 2."
        elif period_duration_value and (
            not period_duration_value.isdigit()
            or not (1 <= int(period_duration_value) <= 180)
        ):
            error = "Period duration must be between 1 and 180 minutes."
        elif working_days == "6" and saturday_end_time is None:
            error = "Enter a valid Saturday schedule end time."
        elif working_days == "6" and not (
            school_start_time < saturday_end_time < school_end_time
        ):
            error = (
                "Saturday's end time must be after school starts and before "
                "the regular school ending time."
            )
        else:
            periods_per_day = int(periods)
            period_duration_minutes = (
                int(period_duration_value) if period_duration_value else None
            )
            saturday_half_day = working_days == "6"
            saturday_cutoff = (
                saturday_end_time if working_days == "6" else school_end_time
            )
            try:
                period_times = _build_period_times(
                    school_start_time,
                    school_end_time,
                    short_break_start_time,
                    short_break_end_time,
                    lunch_start_time,
                    lunch_end_time,
                    periods_per_day,
                    period_duration_minutes,
                    afternoon_break_start_time,
                    afternoon_break_end_time,
                )
                saturday_full_day_times = (
                    _build_period_times(
                        school_start_time,
                        school_end_time,
                        short_break_start_time,
                        short_break_end_time,
                        lunch_start_time,
                        lunch_end_time,
                        periods_per_day,
                        period_duration_minutes,
                        afternoon_break_start_time,
                        afternoon_break_end_time,
                        skip_lunch=True,
                    )
                    if working_days == "6"
                    else []
                )
            except ValueError as time_error:
                error = str(time_error)
                period_times = []
                saturday_full_day_times = []

            saturday_period_times = [
                period_time
                for period_time in saturday_full_day_times
                if period_time[1] <= saturday_cutoff
            ]
            if working_days == "6" and not saturday_period_times and not error:
                error = (
                    "The school schedule must include at least one period ending "
                    "by the selected Saturday end time."
                )

            if not error:
                sections_list = list(dict.fromkeys(
                    section.strip().upper()
                    for section in sections.split(',')
                    if section.strip()
                ))
                if not sections_list:
                    error = "Enter at least one valid section."
                else:
                    working_day_count = int(working_days)
                    day_names = (
                        ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday']
                        if working_day_count == 5
                        else ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday']
                    )
                    periods_by_day = {
                        day: (
                            len(saturday_period_times)
                            if working_day_count == 6 and day == 'Saturday'
                            else periods_per_day
                        )
                        for day in day_names
                    }
                    period_times_by_day = {
                        day: (
                            saturday_period_times
                            if working_day_count == 6 and day == 'Saturday'
                            else period_times
                        )
                        for day in day_names
                    }
                    teachers = [
                        teacher for teacher in Teacher.objects.all()
                        if teacher.subjects.strip()
                    ]
                    required_teachers = len(selected_classes) * len(sections_list)

                    if not teachers:
                        error = "Add at least one teacher with assigned subjects before generating."
                    elif not any(
                        subject.strip()
                        for teacher in teachers
                        for subject in teacher.subjects.split(',')
                    ):
                        error = "Enter at least one subject in a teacher profile."
                    elif len(teachers) < required_teachers:
                        error = (
                            f"{required_teachers} class-section groups need teachers "
                            f"at the same time, but only {len(teachers)} teachers have "
                            "subjects assigned. Add more qualified teachers or generate "
                            "fewer class sections."
                        )
                    else:
                        subject_names = []
                        for teacher in teachers:
                            for subject in teacher.subjects.split(','):
                                subject = subject.strip()
                                if subject and subject not in subject_names:
                                    subject_names.append(subject)

                        ga_teachers = [
                            GATeacher(
                                teacher_id=str(teacher.pk),
                                name=teacher.full_name,
                                subjects=frozenset(
                                    (
                                        [subject.strip()
                                         for subject in teacher.subjects.split(',')
                                         if subject.strip()]
                                        + (["Class Teacher"]
                                           if teacher.class_name and teacher.section
                                           else [])
                                    )
                                ),
                            )
                            for teacher in teachers
                        ]
                        slots = [
                            Slot(
                                slot_id=f"{day}-{period_number}",
                                day=day,
                                period=period_number,
                            )
                            for day in day_names
                            for period_number in range(
                                1,
                                periods_by_day[day] + 1,
                            )
                        ]
                        slots_by_id = {slot.slot_id: slot for slot in slots}

                        genes = []
                        subject_index = 0
                        for class_number in selected_classes:
                            for section_name in sections_list:
                                class_id = f"Class {class_number}|{section_name}"
                                classroom = GARoom(
                                    room_id=f"ROOM-{class_number}-{section_name}",
                                    name=f"Class {class_number} Section {section_name}",
                                    room_type="regular",
                                )
                                for day in day_names:
                                    for period_number in range(
                                        1,
                                        periods_by_day[day] + 1,
                                    ):
                                        class_teacher = next(
                                            (
                                                teacher for teacher in teachers
                                                if teacher.class_name.strip().lower()
                                                in (
                                                    f"class {class_number}".lower(),
                                                    str(class_number).lower(),
                                                )
                                                and teacher.section.strip().lower()
                                                == section_name.strip().lower()
                                            ),
                                            None,
                                        )
                                        if period_number == 1 and class_teacher is not None:
                                            subject = "Class Teacher"
                                            allowed_teacher_ids = [str(class_teacher.pk)]
                                        else:
                                            subject = subject_names[
                                                subject_index % len(subject_names)
                                            ]
                                            subject_index += 1
                                            allowed_teacher_ids = None
                                        genes.append(make_candidate_assignments(
                                            lesson_id=(
                                                f"{class_number}-{section_name}-"
                                                f"{day}-P{period_number}"
                                            ),
                                            class_id=class_id,
                                            subject_id=subject,
                                            slots=[slots_by_id[f"{day}-{period_number}"]],
                                            teachers=ga_teachers,
                                            rooms=[classroom],
                                            allowed_teacher_ids=allowed_teacher_ids,
                                        ))

                        subjects_without_teachers = sorted({
                            gene.subject_id
                            for gene in genes
                            if not gene.candidates
                        })
                        ga_result = None
                        if subjects_without_teachers:
                            error = (
                                "No teacher is assigned to these subjects: "
                                + ", ".join(subjects_without_teachers)
                                + ". Add those subjects to a teacher's profile."
                            )
                        else:
                            initial_chromosome, blocked_slot = (
                                _build_teacher_assignment_seed(genes)
                            )
                            if initial_chromosome is None:
                                day_name, period_number = blocked_slot.rsplit('-', 1)
                                affected_lessons = [
                                    f"{gene.class_id.replace('|', ' Section ')} "
                                    f"({gene.subject_id})"
                                    for gene in genes
                                    if gene.candidates
                                    and gene.candidates[0].slot_id == blocked_slot
                                ]
                                error = (
                                    f"No conflict-free teacher assignment is possible "
                                    f"on {day_name}, period {period_number}. "
                                    "These simultaneous lessons need distinct qualified "
                                    "teachers: " + ", ".join(affected_lessons)
                                    + ". Add teachers qualified for these subjects."
                                )
                            else:
                                ga_result = run_genetic_algorithm(
                                    genes,
                                    initial_chromosome=initial_chromosome,
                                    config=GAConfig(
                                        population_size=40,
                                        generations=80,
                                        min_generations=20,
                                        mutation_rate=0.15,
                                        random_seed=17,
                                    ),
                                )

                        if ga_result is not None and not ga_result.feasible:
                            teacher_names = {
                                str(teacher.pk): teacher.full_name
                                for teacher in teachers
                            }
                            conflict_examples = []
                            for conflict in ga_result.hard_conflicts[:3]:
                                for teacher_id, teacher_name in teacher_names.items():
                                    conflict = conflict.replace(
                                        f"Teacher conflict: {teacher_id} has",
                                        f"Teacher conflict: {teacher_name} has",
                                    )
                                conflict_examples.append(conflict)
                            error = (
                                "The GA found no conflict-free schedule. "
                                f"It detected {len(ga_result.hard_conflicts)} conflicts. "
                                "Examples: " + "; ".join(conflict_examples)
                            )
                        elif ga_result is not None:
                            teacher_by_id = {
                                str(teacher.pk): teacher for teacher in teachers
                            }
                            with transaction.atomic():
                                TimetableSettings.objects.create(
                                    school_start=school_start_time,
                                    school_end=school_end_time,
                                    working_days=working_day_count,
                                    periods_per_day=periods_per_day,
                                    period_duration_minutes=period_duration_minutes,
                                    saturday_half_day=saturday_half_day,
                                    saturday_end=(
                                        saturday_end_time
                                        if working_day_count == 6 else None
                                    ),
                                    saturday_periods=(
                                        len(saturday_period_times)
                                        if working_day_count == 6 else None
                                    ),
                                    short_break_start=short_break_start_time,
                                    short_break_end=short_break_end_time,
                                    lunch_start=lunch_start_time,
                                    lunch_end=lunch_end_time,
                                    afternoon_break_start=afternoon_break_start_time,
                                    afternoon_break_end=afternoon_break_end_time,
                                    classes=','.join(selected_classes),
                                    sections=','.join(sections_list),
                                )
                                TimetablePeriod.objects.filter(
                                    class_name__in=[
                                        f"Class {number}" for number in selected_classes
                                    ],
                                    section__in=sections_list,
                                    day__in=day_names,
                                ).delete()

                                for assignment in ga_result.assignments:
                                    class_name, section_name = assignment.class_id.split('|', 1)
                                    period_start, period_end = period_times_by_day[
                                        assignment.day
                                    ][assignment.period - 1]
                                    TimetablePeriod.objects.create(
                                        class_name=class_name,
                                        section=section_name,
                                        day=assignment.day,
                                        period=assignment.period,
                                        subject=assignment.subject_id,
                                        teacher=teacher_by_id.get(assignment.teacher_id),
                                        start_time=period_start,
                                        end_time=period_end,
                                    )
                            success = (
                                f"Timetable generated successfully with "
                                f"{len(ga_result.assignments)} periods."
                            )

    return render(request, 'create_timetable.html', {
        'error': error,
        'success': success,
        'saturday_end_value': saturday_end_value,
        'period_duration_value': period_duration_value,
        'afternoon_break_start_value': request.POST.get(
            'afternoon_break_start',
            '',
        ),
        'afternoon_break_end_value': request.POST.get(
            'afternoon_break_end',
            '',
        ),
    })


@login_required
def general_timetable(request):
    if request.user.role not in ['PRINCIPAL', 'VICE_PRINCIPAL']:
        return redirect('dashboard')

    all_periods = TimetablePeriod.objects.select_related('teacher')
    class_options = list(
        all_periods.order_by('class_name').values_list('class_name', flat=True).distinct()
    )
    section_options = list(
        all_periods.order_by('section').values_list('section', flat=True).distinct()
    )
    selected_class = request.GET.get('class_name', '').strip()
    selected_section = request.GET.get('section', '').strip()

    if selected_class in class_options:
        section_options = list(
            all_periods.filter(class_name=selected_class)
            .order_by('section').values_list('section', flat=True).distinct()
        )
    else:
        selected_class = ''
        selected_section = ''

    selected_periods = TimetablePeriod.objects.none()
    if selected_class and selected_section in section_options:
        selected_periods = all_periods.filter(
            class_name=selected_class,
            section=selected_section,
        )
    else:
        selected_section = ''

    day_order = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday']
    available_days = set(selected_periods.values_list('day', flat=True))
    timetable_days = [day for day in day_order if day in available_days]
    saved_periods = list(selected_periods.order_by('day', 'period'))
    max_period = max((period.period for period in saved_periods), default=0)
    period_numbers = list(range(1, max_period + 1))

    selected_settings = (
        _settings_for_class(selected_class, selected_section)
        if selected_class and selected_section else None
    )
    saturday_cutoff = _saturday_cutoff_for_settings(selected_settings)

    period_time_lookup = {}
    period_lookup = {
        (period.day, period.period): period for period in saved_periods
    }
    for period in saved_periods:
        if period.period not in period_time_lookup:
            period_time_lookup[period.period] = {
                'start_time': period.start_time,
                'end_time': period.end_time,
            }

    configured_period_times = []
    if selected_settings and max_period:
        configured_period_times = _settings_period_times(selected_settings)
    configured_saturday_period_times = (
        _settings_period_times(selected_settings, saturday=True)
        if selected_settings and 'Saturday' in timetable_days else []
    )

    period_headers = [
        {
            'number': number,
            'start_time': (
                period_time_lookup.get(number, {}).get('start_time')
                or (configured_period_times[number - 1][0]
                    if number <= len(configured_period_times) else None)
            ),
            'end_time': (
                period_time_lookup.get(number, {}).get('end_time')
                or (configured_period_times[number - 1][1]
                    if number <= len(configured_period_times) else None)
            ),
        }
        for number in period_numbers
    ]
    break_times = []
    if selected_settings:
        break_times = [
            {
                'label': 'Short Break',
                'start_time': selected_settings.short_break_start,
                'end_time': selected_settings.short_break_end,
            },
            {
                'label': 'Lunch',
                'start_time': selected_settings.lunch_start,
                'end_time': selected_settings.lunch_end,
            },
        ]
        if (
            selected_settings.afternoon_break_start
            and selected_settings.afternoon_break_end
        ):
            break_times.append({
                'label': 'Afternoon Break',
                'start_time': selected_settings.afternoon_break_start,
                'end_time': selected_settings.afternoon_break_end,
            })

    schedule_columns = [
        {
            'kind': 'period',
            'number': period_header['number'],
            'start_time': period_header['start_time'],
            'end_time': period_header['end_time'],
        }
        for period_header in period_headers
    ]
    schedule_columns.extend(
        {'kind': 'break', **break_time}
        for break_time in break_times
    )
    schedule_columns.sort(
        key=lambda column: column['start_time'] or time_type.min
    )

    timetable_rows = []
    for day in timetable_days:
        is_saturday = day == 'Saturday'
        saturday_half_day = is_saturday and (
            selected_settings is None
            or saturday_cutoff < selected_settings.school_end
        )
        cells = []
        for column in schedule_columns:
            if column['kind'] == 'period':
                saturday_start = column['start_time']
                saturday_end = column['end_time']
                if is_saturday:
                    if column['number'] <= len(configured_saturday_period_times):
                        saturday_start, saturday_end = (
                            configured_saturday_period_times[
                                column['number'] - 1
                            ]
                        )
                    elif (day, column['number']) in period_lookup:
                        saturday_period = period_lookup[(day, column['number'])]
                        saturday_start = saturday_period.start_time
                        saturday_end = saturday_period.end_time
                is_afternoon = (
                    is_saturday
                    and saturday_end is not None
                    and saturday_end > saturday_cutoff
                )
                cells.append({
                    'kind': 'period',
                    'lesson': (
                        None if is_afternoon
                        else period_lookup.get((day, column['number']))
                    ),
                    'show_time': is_saturday,
                    'is_half_day': is_afternoon,
                    'start_time': saturday_start,
                    'end_time': saturday_end,
                })
            else:
                is_after_half_day = (
                    is_saturday
                    and column['start_time'] >= saturday_cutoff
                )
                is_saturday_lunch = (
                    is_saturday and column['label'] == 'Lunch'
                )
                cells.append({
                    'kind': 'break',
                    'label': column['label'],
                    'start_time': column['start_time'],
                    'end_time': (
                        min(column['end_time'], saturday_cutoff)
                        if is_saturday else column['end_time']
                    ),
                    'applies': not is_after_half_day and not is_saturday_lunch,
                    'not_scheduled': is_saturday_lunch,
                })
        timetable_rows.append({
            'day': day,
            'is_half_day': saturday_half_day,
            'cells': cells,
        })

    return render(request, 'general_timetable.html', {
        'class_options': class_options,
        'section_options': section_options,
        'selected_class': selected_class,
        'selected_section': selected_section,
        'period_numbers': period_numbers,
        'period_headers': period_headers,
        'schedule_columns': schedule_columns,
        'timetable_rows': timetable_rows,
        'break_times': break_times,
        'column_count': len(schedule_columns) + 1,
        'has_selection': bool(selected_class and selected_section),
    })


@login_required
def update_timetable(request):
    if request.user.role not in ['PRINCIPAL', 'VICE_PRINCIPAL']:
        return redirect('dashboard')

    error = ""
    success = ""
    class_name = request.POST.get('class_name', request.GET.get('class_name', '')).strip()
    section = request.POST.get('section', request.GET.get('section', '')).strip()
    day = request.POST.get('day', request.GET.get('day', 'Monday')).strip()
    substitution_date = request.POST.get('date', request.GET.get('date', '')).strip()
    try:
        selected_date = date_type.fromisoformat(substitution_date)
    except ValueError:
        selected_date = None
    if selected_date:
        day = selected_date.strftime('%A')
    selected_settings = (
        _settings_for_class(class_name, section)
        if class_name and section else None
    )
    saturday_cutoff = _saturday_cutoff_for_settings(selected_settings)

    if request.method == "POST":
        action = request.POST.get('action')
        period_value = request.POST.get('period', '')
        try:
            period_number = int(period_value)
        except (TypeError, ValueError):
            period_number = 0

        if action == 'modify_period':
            subject = request.POST.get('subject', '').strip()
            teacher_id = request.POST.get('teacher') or None
            if not all([class_name, section, day, period_number, subject]):
                error = "Select a class, section, day and period, then enter a subject."
            elif day == 'Saturday' and not any(
                item['period'] == period_number
                for item in _daily_period_rows(
                    class_name, section, day, selected_date
                )
            ):
                error = (
                    "That Saturday period is unavailable. Periods after the "
                    "half-day cutoff "
                    "require the selected Saturday to be converted to a full day."
                )
            elif teacher_id and not Teacher.objects.filter(pk=teacher_id).exists():
                error = "Select a valid teacher."
            else:
                available_slot = next((
                    item for item in _daily_period_rows(
                        class_name, section, day, selected_date
                    )
                    if item['period'] == period_number
                ), None)
                defaults = {'subject': subject, 'teacher_id': teacher_id}
                if available_slot:
                    defaults.update({
                        'start_time': available_slot['start_time'],
                        'end_time': available_slot['end_time'],
                    })
                TimetablePeriod.objects.update_or_create(
                    class_name=class_name,
                    section=section,
                    day=day,
                    period=period_number,
                    defaults=defaults,
                )
                success = f"Period {period_number} updated successfully."

        elif action == 'substitute':
            absent_teacher_id = request.POST.get('absent_teacher')
            substitute_teacher_id = request.POST.get('substitute_teacher')
            subject = request.POST.get('subject', '').strip()
            try:
                parsed_date = date_type.fromisoformat(substitution_date)
            except ValueError:
                parsed_date = None

            if not all([
                parsed_date,
                class_name,
                section,
                period_number,
                absent_teacher_id,
                substitute_teacher_id,
            ]):
                error = "Complete all teacher substitution fields."
            elif absent_teacher_id == substitute_teacher_id:
                error = "The substitute teacher must be different from the absent teacher."
            else:
                absent_teacher = Teacher.objects.filter(
                    pk=absent_teacher_id
                ).first()
                substitute_teacher = Teacher.objects.filter(
                    pk=substitute_teacher_id
                ).first()
                if absent_teacher is None or substitute_teacher is None:
                    error = "Select valid absent and substitute teachers."

            if not error and absent_teacher is not None and substitute_teacher is not None:
                weekday = parsed_date.strftime('%A')
                day = weekday
                scheduled_period = TimetablePeriod.objects.filter(
                    class_name=class_name,
                    section=section,
                    day=weekday,
                    period=period_number,
                ).first()
                if weekday == 'Saturday' and not any(
                    item['period'] == period_number
                    for item in _daily_period_rows(
                        class_name, section, weekday, parsed_date
                    )
                ):
                    error = (
                        "That Saturday period is unavailable. Periods after the "
                        "half-day cutoff require a full-day override."
                    )
                elif (
                    scheduled_period
                    and scheduled_period.teacher_id
                    and scheduled_period.teacher_id != absent_teacher.pk
                ):
                    error = (
                        "The selected absent teacher is not assigned to this "
                        "class period."
                    )
                elif TimetablePeriod.objects.filter(
                    day=weekday,
                    period=period_number,
                    teacher=substitute_teacher,
                ).exclude(
                    class_name=class_name,
                    section=section,
                ).exists():
                    error = (
                        "That teacher is already assigned to another class during "
                        f"period {period_number} on {weekday}."
                    )
                elif TeacherSubstitution.objects.filter(
                    date=parsed_date,
                    period=period_number,
                    substitute_teacher=substitute_teacher,
                ).exclude(
                    class_name=class_name,
                    section=section,
                ).exists():
                    error = (
                        "That teacher already has a substitution during this "
                        "period and date."
                    )
                else:
                    if not subject and scheduled_period:
                        subject = scheduled_period.subject
                    TeacherSubstitution.objects.create(
                        date=parsed_date,
                        class_name=class_name,
                        section=section,
                        period=period_number,
                        absent_teacher=absent_teacher,
                        substitute_teacher=substitute_teacher,
                        subject=subject,
                    )
                    absent_teacher.refresh_from_db(fields=['email'])
                    substitute_teacher.refresh_from_db(fields=['email'])

                    date_label = parsed_date.strftime('%d %B %Y')
                    day_label = parsed_date.strftime('%A')
                    period_slot = next(
                        (
                            item for item in _daily_period_rows(
                                class_name,
                                section,
                                weekday,
                                parsed_date,
                            )
                            if item['period'] == period_number
                        ),
                        None,
                    )
                    period_start = (
                        period_slot['start_time']
                        if period_slot else scheduled_period.start_time
                        if scheduled_period else None
                    )
                    period_end = (
                        period_slot['end_time']
                        if period_slot else scheduled_period.end_time
                        if scheduled_period else None
                    )
                    period_timing = (
                        f"{period_start.strftime('%H:%M')} - "
                        f"{period_end.strftime('%H:%M')}"
                        if period_start and period_end
                        else "Timing unavailable"
                    )
                    subject_label = subject or "Not specified"
                    class_section = f"{class_name} - Section {section}"

                    email_details = [
                        (
                            'email_absent_teacher',
                            absent_teacher,
                            (
                                f"Substitution Notice: {class_name}-{section}, "
                                f"Period {period_number} on {date_label}"
                            ),
                            (
                                f"Dear {absent_teacher.full_name},\n\n"
                                f"This is to inform you that you have been marked "
                                f"absent for {class_section}, Period {period_number} "
                                f"({period_timing}) for the subject "
                                f"{subject_label} on {date_label} ({day_label}).\n\n"
                                f"This class has been assigned to "
                                f"{substitute_teacher.full_name} as your substitute.\n\n"
                                "Regards,\nSchool Administration"
                            ),
                        ),
                        (
                            'email_substitute_teacher',
                            substitute_teacher,
                            (
                                f"Substitution Duty Assigned: {class_name}-{section}, "
                                f"Period {period_number} on {date_label}"
                            ),
                            (
                                f"Dear {substitute_teacher.full_name},\n\n"
                                f"{absent_teacher.full_name} is absent on "
                                f"{date_label} ({day_label}). You have been assigned "
                                "to take their class as a substitute:\n\n"
                                f"- Class & Section: {class_section}\n"
                                f"- Period & Timing: Period {period_number} "
                                f"({period_timing})\n"
                                f"- Subject: {subject_label}\n\n"
                                "Please ensure timely attendance for this period.\n\n"
                                "Regards,\nSchool Administration"
                            ),
                        ),
                    ]
                    requested_notifications = []
                    for notification in email_details:
                        field_name = notification[0]
                        selected_values = request.POST.getlist(field_name)
                        if selected_values and '1' not in selected_values:
                            continue
                        requested_notifications.append(notification)

                    sent_recipients = []
                    failed_recipients = []
                    recipient_list = []
                    notifications_by_email = {}
                    for _, recipient, mail_subject, mail_body in requested_notifications:
                        recipient_email = (recipient.email or '').strip()
                        if not recipient_email:
                            failed_recipients.append(
                                f"{recipient.full_name}: no registered email address"
                            )
                            continue
                        try:
                            validate_email(recipient_email)
                        except ValidationError:
                            failed_recipients.append(
                                f"{recipient.full_name}: no valid registered email address"
                            )
                            continue

                        email_key = recipient_email.casefold()
                        if email_key not in notifications_by_email:
                            recipient_list.append(recipient_email)
                            notifications_by_email[email_key] = []
                        notifications_by_email[email_key].append(
                            (recipient, mail_subject, mail_body)
                        )

                    from_email = ''
                    sender_candidates = (
                        request.session.get('principal_email', ''),
                        getattr(request.user, 'email', ''),
                        settings.EMAIL_HOST_USER,
                        settings.DEFAULT_FROM_EMAIL,
                    )
                    for sender_candidate in sender_candidates:
                        sender_candidate = (sender_candidate or '').strip()
                        if not sender_candidate:
                            continue
                        try:
                            validate_email(sender_candidate)
                        except ValidationError:
                            continue
                        from_email = sender_candidate
                        break

                    if recipient_list and not from_email:
                        failed_recipients.append(
                            "No valid sender email is available in the login "
                            "session or email settings"
                        )
                    elif recipient_list:
                        for recipient_email in recipient_list:
                            recipient_notifications = notifications_by_email[
                                recipient_email.casefold()
                            ]
                            notification_recipients = ', '.join(
                                recipient.full_name
                                for recipient, _, _ in recipient_notifications
                            )
                            if len(recipient_notifications) == 1:
                                _, mail_subject, mail_body = recipient_notifications[0]
                            else:
                                mail_subject = (
                                    f"Substitution Assignment: {class_name}-{section}, "
                                    f"Period {period_number} on {date_label}"
                                )
                                mail_body = '\n\n'.join(
                                    f"{notification_subject}\n\n{notification_body}"
                                    for _, notification_subject, notification_body
                                    in recipient_notifications
                                )

                            try:
                                sent_count = send_mail(
                                    mail_subject,
                                    mail_body,
                                    from_email,
                                    [recipient_email],
                                    fail_silently=False,
                                )
                            except (
                                OSError,
                                smtplib.SMTPException,
                                ValueError,
                            ) as email_error:
                                exception_message = str(email_error)
                                for secret in (
                                    settings.EMAIL_HOST_USER.strip(),
                                    settings.EMAIL_HOST_PASSWORD.strip(),
                                ):
                                    if secret:
                                        exception_message = exception_message.replace(
                                            secret,
                                            '[redacted]',
                                        )
                                logger.error(
                                    (
                                        "Substitution email failed for %s on "
                                        "%s, period %s: exception_type=%s "
                                        "exception_message=%s smtp_email_set=%s "
                                        "smtp_app_password_length_is_16=%s"
                                    ),
                                    recipient_email,
                                    parsed_date,
                                    period_number,
                                    type(email_error).__name__,
                                    exception_message,
                                    bool(settings.EMAIL_HOST_USER.strip()),
                                    len(settings.EMAIL_HOST_PASSWORD.strip()) == 16,
                                )
                                failed_recipients.append(
                                    f"{notification_recipients}: "
                                    f"{type(email_error).__name__}: "
                                    f"{exception_message or 'no additional error details'}"
                                )
                            else:
                                if sent_count:
                                    sent_recipients.append(recipient_email)
                                else:
                                    failed_recipients.append(
                                        f"{notification_recipients}: email was not sent"
                                    )

                    if sent_recipients:
                        success = (
                            "Substitution saved. Emails sent to "
                            + ", ".join(sent_recipients)
                            + "."
                        )
                    elif not requested_notifications:
                        success = (
                            "Substitution saved. No email notifications were selected."
                        )
                    else:
                        success = "Substitution saved."
                    if failed_recipients:
                        error = (
                            "Email notification issue(s): "
                            + "; ".join(failed_recipients)
                            + "."
                        )

        elif action == 'adjust_schedule':
            start_time = request.POST.get('start_time') or None
            end_time = request.POST.get('end_time') or None
            if not all([class_name, section, day, period_number, start_time, end_time]):
                error = "Select a class, section, day and period, then enter both times."
            elif day == 'Saturday' and not any(
                item['period'] == period_number
                for item in _daily_period_rows(
                    class_name, section, day, selected_date
                )
            ):
                error = (
                    "That Saturday period is unavailable. Periods after the "
                    "half-day cutoff "
                    "require the selected Saturday to be converted to a full day."
                )
            elif (
                day == 'Saturday'
                and not _saturday_is_full_day(
                    selected_date, class_name, section
                )
                and end_time > saturday_cutoff.isoformat()
            ):
                error = (
                    "A half-day Saturday period must end by "
                    f"{saturday_cutoff.strftime('%H:%M')}."
                )
            elif start_time >= end_time:
                error = "Period end time must be after the start time."
            else:
                period, _ = TimetablePeriod.objects.get_or_create(
                    class_name=class_name,
                    section=section,
                    day=day,
                    period=period_number,
                    defaults={'subject': 'Free Period'},
                )
                period.start_time = time_type.fromisoformat(start_time)
                period.end_time = time_type.fromisoformat(end_time)
                period.save(update_fields=['start_time', 'end_time'])
                success = f"Period {period_number} timing adjusted successfully."

    periods = (
        _daily_period_rows(class_name, section, day, selected_date)
        if class_name and section else []
    )
    is_saturday_date = bool(selected_date and selected_date.weekday() == 5)
    saturday_full_day_enabled = _saturday_is_full_day(
        selected_date, class_name, section
    )

    return render(request, 'update_timetable.html', {
        'teachers': Teacher.objects.all().order_by('full_name'),
        'periods': periods,
        'class_name': class_name,
        'section': section,
        'day': day,
        'date': substitution_date,
        'is_saturday_date': is_saturday_date,
        'saturday_full_day_enabled': saturday_full_day_enabled,
        'saturday_cutoff': saturday_cutoff,
        'error': error,
        'success': success,
        'days': ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'],
    })


@login_required
def api_daily_timetable(request):
    if request.user.role not in ['PRINCIPAL', 'VICE_PRINCIPAL']:
        return JsonResponse({'error': 'You are not allowed to view timetables.'}, status=403)
    if request.method != 'GET':
        return JsonResponse({'error': 'Use GET to retrieve a daily timetable.'}, status=405)

    class_name = request.GET.get('class_name', '').strip()
    section = request.GET.get('section', '').strip()
    date_value = request.GET.get('date', '').strip()
    if not class_name or not section or not date_value:
        return JsonResponse({
            'error': 'Class, section, and date are required.',
        }, status=400)
    try:
        selected_date = date_type.fromisoformat(date_value)
    except ValueError:
        return JsonResponse({'error': 'Enter a valid date.'}, status=400)

    day = selected_date.strftime('%A')
    periods = _daily_period_rows(class_name, section, day, selected_date)
    return JsonResponse({
        'date': selected_date.isoformat(),
        'day': day,
        'is_full_day': _saturday_is_full_day(
            selected_date, class_name, section
        ),
        'periods': [
            {
                'period': item['period'],
                'subject': item['subject'],
                'teacher': (
                    item['teacher'].full_name if item['teacher'] else None
                ),
                'start_time': (
                    item['start_time'].strftime('%H:%M')
                    if item['start_time'] else None
                ),
                'end_time': (
                    item['end_time'].strftime('%H:%M')
                    if item['end_time'] else None
                ),
                'is_assigned': item['is_assigned'],
                'substitution': (
                    {
                        'teacher': item['substitution'].substitute_teacher.full_name,
                        'subject': item['substitution'].subject,
                    }
                    if item['substitution'] else None
                ),
            }
            for item in periods
        ],
    })


@login_required
def api_toggle_saturday_full_day(request):
    if request.user.role not in ['PRINCIPAL', 'VICE_PRINCIPAL']:
        return JsonResponse({'error': 'You are not allowed to update timetables.'}, status=403)
    if request.method != 'POST':
        return JsonResponse({'error': 'Use POST to update the Saturday schedule.'}, status=405)

    class_name = request.POST.get('class_name', '').strip()
    section = request.POST.get('section', '').strip()
    date_value = request.POST.get('date', '').strip()
    full_day_value = request.POST.get('is_full_day', '').strip().lower()
    if not class_name or not section or not date_value:
        return JsonResponse({
            'error': 'Class, section, and date are required.',
        }, status=400)
    try:
        selected_date = date_type.fromisoformat(date_value)
    except ValueError:
        return JsonResponse({'error': 'Enter a valid date.'}, status=400)
    if selected_date.weekday() != 5:
        return JsonResponse({'error': 'The selected date is not a Saturday.'}, status=400)
    timetable_settings = _settings_for_class(class_name, section)
    if timetable_settings is None or timetable_settings.working_days != 6:
        return JsonResponse({
            'error': 'No Monday-Saturday timetable is configured for this class.',
        }, status=400)
    if full_day_value not in {'true', 'false', '1', '0', 'on', 'off'}:
        return JsonResponse({'error': 'Choose whether Saturday is full day.'}, status=400)

    is_full_day = full_day_value in {'true', '1', 'on'}
    override, _ = SaturdayScheduleOverride.objects.update_or_create(
        date=selected_date,
        class_name=class_name,
        section=section,
        defaults={'is_full_day': is_full_day},
    )
    return JsonResponse({
        'date': selected_date.isoformat(),
        'class_name': class_name,
        'section': section,
        'is_full_day': override.is_full_day,
    })


@login_required
def export_timetable(request):
    if request.user.role not in ['PRINCIPAL', 'VICE_PRINCIPAL']:
        return redirect('dashboard')

    periods = TimetablePeriod.objects.select_related('teacher')
    class_name = request.GET.get('class_name', '').strip()
    section = request.GET.get('section', '').strip()
    day = request.GET.get('day', '').strip()
    if class_name:
        periods = periods.filter(class_name=class_name)
    if section:
        periods = periods.filter(section=section)
    if day:
        periods = periods.filter(day=day)

    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = 'attachment; filename="timetable.csv"'
    writer = csv.writer(response)
    writer.writerow([
        'Class', 'Section', 'Day', 'Period', 'Subject', 'Teacher',
        'Start Time', 'End Time',
    ])
    for period in periods.order_by('day', 'period'):
        writer.writerow([
            period.class_name,
            period.section,
            period.day,
            period.period,
            period.subject,
            period.teacher.full_name if period.teacher else '',
            period.start_time or '',
            period.end_time or '',
        ])
    return response


@login_required
def records(request):
    if request.user.role not in ['PRINCIPAL', 'VICE_PRINCIPAL']:
        return redirect('dashboard')

    substitutions = TeacherSubstitution.objects.select_related(
        'absent_teacher',
        'substitute_teacher',
    )
    return render(request, 'records.html', {
        'substitutions': substitutions,
        'teachers': Teacher.objects.order_by('full_name'),
        'total_substitutions': substitutions.count(),
        'today_substitutions': substitutions.filter(date=date_type.today()).count(),
    })


@login_required
def export_records(request):
    if request.user.role not in ['PRINCIPAL', 'VICE_PRINCIPAL']:
        return redirect('dashboard')

    substitutions = TeacherSubstitution.objects.select_related(
        'absent_teacher',
        'substitute_teacher',
    ).order_by('-date', 'period')

    response = HttpResponse(content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = (
        'attachment; filename="substitution_records.csv"'
    )
    writer = csv.writer(response)
    writer.writerow([
        'Date',
        'Absent Teacher',
        'Substitute Teacher',
        'Class',
        'Section',
        'Subject',
        'Period',
    ])
    for substitution in substitutions:
        writer.writerow([
            substitution.date,
            substitution.absent_teacher.full_name,
            substitution.substitute_teacher.full_name,
            substitution.class_name,
            substitution.section,
            substitution.subject or '-',
            substitution.period,
        ])
    return response
