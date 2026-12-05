from unittest.mock import patch
from datetime import date

from django.core import mail
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from .models import (
    CustomUser,
    SaturdayScheduleOverride,
    Teacher,
    TeacherSubstitution,
    TimetablePeriod,
    TimetableSettings,
)
from .views import _build_teacher_assignment_seed
from timetable_ga import (
    Assignment,
    Candidate,
    GAConfig,
    Gene,
    _conflicts,
    run_genetic_algorithm,
)


class GeneticAlgorithmScoringTests(SimpleTestCase):
    def test_duplicate_chromosomes_are_scored_once_per_generation(self):
        gene = Gene(
            lesson_id='lesson-1',
            class_id='Class 1|A',
            subject_id='Mathematics',
            candidates=[
                Candidate(
                    teacher_id='1',
                    room_id='room-1',
                    slot_id='Monday-1',
                    day='Monday',
                    period=1,
                )
            ],
        )

        with patch(
            'timetable_ga._evaluate',
            return_value=(0.0, [], 0.0, []),
        ) as evaluate:
            result = run_genetic_algorithm(
                [gene],
                config=GAConfig(population_size=5, generations=2),
            )

        self.assertTrue(result.feasible)
        self.assertEqual(evaluate.call_count, 2)


class GeneticAlgorithmConflictTests(SimpleTestCase):
    def test_conflict_checker_reports_each_double_booking_type(self):
        first = Assignment(
            lesson_id='lesson-1',
            class_id='Class 1|A',
            subject_id='Mathematics',
            teacher_id='teacher-1',
            room_id='room-1',
            slot_id='Monday-1',
            day='Monday',
            period=1,
        )
        second = Assignment(
            lesson_id='lesson-2',
            class_id='Class 1|A',
            subject_id='Science',
            teacher_id='teacher-1',
            room_id='room-1',
            slot_id='Monday-1',
            day='Monday',
            period=1,
        )

        conflicts = _conflicts([first, second])

        self.assertEqual(len(conflicts), 3)
        self.assertTrue(any(conflict.startswith('Class conflict:') for conflict in conflicts))
        self.assertTrue(any(conflict.startswith('Teacher conflict:') for conflict in conflicts))
        self.assertTrue(any(conflict.startswith('Room conflict:') for conflict in conflicts))


class TeacherAssignmentSeedTests(SimpleTestCase):
    def test_seed_matches_distinct_teachers_for_parallel_lessons(self):
        first_candidate = Candidate(
            teacher_id='teacher-1',
            room_id='room-1',
            slot_id='Monday-1',
            day='Monday',
            period=1,
        )
        second_teacher_candidate = Candidate(
            teacher_id='teacher-2',
            room_id='room-2',
            slot_id='Monday-1',
            day='Monday',
            period=1,
        )
        genes = [
            Gene('lesson-1', 'Class 1|A', 'Mathematics', [first_candidate]),
            Gene(
                'lesson-2',
                'Class 2|A',
                'Mathematics',
                [first_candidate, second_teacher_candidate],
            ),
        ]

        seed, blocked_slot = _build_teacher_assignment_seed(genes)

        self.assertIsNone(blocked_slot)
        self.assertIsNotNone(seed)
        self.assertNotEqual(
            genes[0].candidates[seed[0]].teacher_id,
            genes[1].candidates[seed[1]].teacher_id,
        )
        result = run_genetic_algorithm(
            genes,
            initial_chromosome=seed,
            config=GAConfig(
                population_size=5,
                generations=5,
                min_generations=2,
            ),
        )
        self.assertTrue(result.feasible)

    def test_seed_reports_a_slot_with_insufficient_qualified_teachers(self):
        candidate = Candidate(
            teacher_id='teacher-1',
            room_id='room-1',
            slot_id='Monday-1',
            day='Monday',
            period=1,
        )
        genes = [
            Gene('lesson-1', 'Class 1|A', 'Mathematics', [candidate]),
            Gene('lesson-2', 'Class 2|A', 'Mathematics', [candidate]),
        ]

        seed, blocked_slot = _build_teacher_assignment_seed(genes)

        self.assertIsNone(seed)
        self.assertEqual(blocked_slot, 'Monday-1')


class TimetableGenerationTests(TestCase):
    def setUp(self):
        user = CustomUser.objects.create_user(
            username='principal',
            password='test-password',
            role='PRINCIPAL',
        )
        self.client.force_login(user)
        Teacher.objects.create(
            full_name='Math Teacher',
            email='math@example.com',
            phone='111',
            department='Math',
            subjects='Mathematics',
        )
        Teacher.objects.create(
            full_name='Science Teacher',
            email='science@example.com',
            phone='222',
            department='Science',
            subjects='Science',
        )
        Teacher.objects.create(
            full_name='Second Math Teacher',
            email='math2@example.com',
            phone='333',
            department='Math',
            subjects='Mathematics',
        )
        Teacher.objects.create(
            full_name='Second Science Teacher',
            email='science2@example.com',
            phone='444',
            department='Science',
            subjects='Science',
        )

    def test_records_page_has_print_and_csv_actions(self):
        response = self.client.get(reverse('records'))

        self.assertContains(response, 'window.print()')
        self.assertContains(response, 'Export CSV')
        self.assertContains(response, reverse('export_records'))

    def test_records_teacher_dropdown_includes_all_registered_teachers(self):
        response = self.client.get(reverse('records'))

        self.assertContains(response, 'id="filter-teacher"')
        self.assertContains(response, 'Search Teacher')
        for teacher in Teacher.objects.all():
            self.assertContains(
                response,
                f'value="{teacher.pk}">{teacher.full_name}</option>',
            )

    def test_records_csv_exports_substitution_rows(self):
        absent_teacher = Teacher.objects.get(email='math@example.com')
        substitute_teacher = Teacher.objects.get(email='math2@example.com')
        TeacherSubstitution.objects.create(
            date=date(2026, 12, 5),
            class_name='Class 1',
            section='A',
            period=2,
            absent_teacher=absent_teacher,
            substitute_teacher=substitute_teacher,
            subject='Mathematics',
        )

        response = self.client.get(reverse('export_records'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'text/csv; charset=utf-8')
        self.assertIn('filename="substitution_records.csv"', response['Content-Disposition'])
        csv_content = response.content.decode('utf-8')
        self.assertIn('Absent Teacher,Substitute Teacher', csv_content)
        self.assertIn('Math Teacher,Second Math Teacher,Class 1,A,Mathematics,2', csv_content)

    def test_generates_parallel_classes_in_separate_sections(self):
        response = self.client.post(reverse('create_timetable'), {
            'school_start': '08:00',
            'school_end': '15:00',
            'working_days': '5',
            'periods': '8',
            'short_break_start': '10:00',
            'short_break_end': '10:15',
            'lunch_start': '12:00',
            'lunch_end': '12:30',
            'afternoon_break_start': '14:00',
            'afternoon_break_end': '14:15',
            'classes': ['1', '2'],
            'sections': 'A',
        })

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Timetable generated successfully')
        self.assertEqual(TimetablePeriod.objects.count(), 80)
        self.assertEqual(
            TimetablePeriod.objects.values('class_name', 'section', 'day').distinct().count(),
            10,
        )

        timetable_response = self.client.get(
            reverse('general_timetable'),
            {'class_name': 'Class 1', 'section': 'A'},
        )
        self.assertContains(timetable_response, 'Class 1')
        self.assertContains(timetable_response, 'Section A')
        self.assertContains(timetable_response, 'Mathematics')
        self.assertContains(timetable_response, 'Short Break')
        self.assertContains(timetable_response, '10:00–10:15')
        self.assertContains(timetable_response, 'Lunch')
        self.assertContains(timetable_response, '12:00–12:30')
        self.assertContains(timetable_response, 'Afternoon Break')
        self.assertContains(timetable_response, '14:00–14:15')

    def test_generated_periods_stay_in_their_assigned_class_slots(self):
        response = self.client.post(reverse('create_timetable'), {
            'school_start': '08:00',
            'school_end': '16:00',
            'working_days': '5',
            'periods': '8',
            'short_break_start': '10:00',
            'short_break_end': '10:15',
            'lunch_start': '12:00',
            'lunch_end': '12:30',
            'afternoon_break_start': '14:30',
            'afternoon_break_end': '14:45',
            'classes': ['9'],
            'sections': 'A',
        })

        self.assertContains(response, 'Timetable generated successfully')
        self.assertEqual(TimetablePeriod.objects.count(), 40)
        for day in ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday']:
            periods = list(TimetablePeriod.objects.filter(
                class_name='Class 9',
                section='A',
                day=day,
            ).order_by('period'))
            self.assertEqual(len(periods), 8)
            self.assertEqual(periods[1].end_time.strftime('%H:%M'), '10:00')
            self.assertEqual(periods[2].start_time.strftime('%H:%M'), '10:15')
            self.assertEqual(periods[3].end_time.strftime('%H:%M'), '12:00')
            self.assertEqual(periods[4].start_time.strftime('%H:%M'), '12:30')
            self.assertEqual(periods[5].end_time.strftime('%H:%M'), '14:30')
            self.assertEqual(periods[6].start_time.strftime('%H:%M'), '14:45')
            self.assertEqual(periods[7].end_time.strftime('%H:%M'), '16:00')

    def test_custom_period_duration_applies_to_every_period(self):
        response = self.client.post(reverse('create_timetable'), {
            'school_start': '08:00',
            'school_end': '16:15',
            'working_days': '5',
            'periods': '8',
            'period_duration_minutes': '45',
            'short_break_start': '10:00',
            'short_break_end': '10:15',
            'lunch_start': '12:00',
            'lunch_end': '12:30',
            'afternoon_break_start': '14:30',
            'afternoon_break_end': '14:45',
            'classes': ['1'],
            'sections': 'A',
        })

        self.assertContains(response, 'Timetable generated successfully')
        self.assertEqual(
            TimetableSettings.objects.get().period_duration_minutes,
            45,
        )
        monday_periods = TimetablePeriod.objects.filter(
            class_name='Class 1',
            section='A',
            day='Monday',
        ).order_by('period')
        self.assertEqual(monday_periods.count(), 8)
        for period in monday_periods:
            start = period.start_time.hour * 60 + period.start_time.minute
            end = period.end_time.hour * 60 + period.end_time.minute
            self.assertEqual(end - start, 45)

        daily_response = self.client.get(reverse('api_daily_timetable'), {
            'class_name': 'Class 1',
            'section': 'A',
            'date': '2026-11-23',
        })
        self.assertEqual(len(daily_response.json()['periods']), 8)
        self.assertEqual(
            daily_response.json()['periods'][0]['end_time'],
            '08:45',
        )

    def test_custom_period_duration_that_does_not_fit_is_rejected(self):
        response = self.client.post(reverse('create_timetable'), {
            'school_start': '08:00',
            'school_end': '16:00',
            'working_days': '5',
            'periods': '8',
            'period_duration_minutes': '120',
            'short_break_start': '10:00',
            'short_break_end': '10:15',
            'lunch_start': '12:00',
            'lunch_end': '12:30',
            'afternoon_break_start': '14:30',
            'afternoon_break_end': '14:45',
            'classes': ['1'],
            'sections': 'A',
        })

        self.assertContains(
            response,
            '8 periods of 120 minutes do not fit',
        )
        self.assertEqual(TimetableSettings.objects.count(), 0)
        self.assertEqual(TimetablePeriod.objects.count(), 0)

    def test_fixed_duration_must_fit_inside_each_two_period_block(self):
        response = self.client.post(reverse('create_timetable'), {
            'school_start': '08:00',
            'school_end': '16:30',
            'working_days': '5',
            'periods': '8',
            'period_duration_minutes': '45',
            'short_break_start': '09:30',
            'short_break_end': '09:45',
            'lunch_start': '11:45',
            'lunch_end': '12:15',
            'afternoon_break_start': '15:15',
            'afternoon_break_end': '15:30',
            'classes': ['1'],
            'sections': 'A',
        })

        self.assertContains(
            response,
            'Each two-period block must fit between its scheduled breaks.',
        )
        self.assertEqual(TimetableSettings.objects.count(), 0)

    def test_create_timetable_exposes_custom_saturday_end_time(self):
        response = self.client.get(reverse('create_timetable'))

        self.assertContains(response, 'Four blocks of 2 periods each.')
        self.assertContains(response, 'name="periods"')
        self.assertContains(response, 'name="afternoon_break_start"')
        self.assertContains(response, 'name="afternoon_break_end"')
        self.assertContains(response, 'Saturday Schedule End Time')
        self.assertContains(response, 'name="saturday_end"')
        self.assertContains(response, 'value="12:30"')
        self.assertContains(response, 'Monday - Saturday')

    def test_create_timetable_requires_exactly_eight_periods(self):
        response = self.client.post(reverse('create_timetable'), {
            'school_start': '08:00',
            'school_end': '16:00',
            'working_days': '5',
            'periods': '7',
            'short_break_start': '10:00',
            'short_break_end': '10:15',
            'lunch_start': '12:00',
            'lunch_end': '12:30',
            'afternoon_break_start': '14:30',
            'afternoon_break_end': '14:45',
            'classes': ['1'],
            'sections': 'A',
        })

        self.assertContains(response, 'exactly 8 periods in four blocks of 2')
        self.assertEqual(TimetableSettings.objects.count(), 0)
        self.assertEqual(TimetablePeriod.objects.count(), 0)

    def test_custom_saturday_end_time_limits_generated_periods(self):
        response = self.client.post(reverse('create_timetable'), {
            'school_start': '08:00',
            'school_end': '16:00',
            'working_days': '6',
            'periods': '8',
            'saturday_end': '10:00',
            'short_break_start': '10:00',
            'short_break_end': '10:15',
            'lunch_start': '12:00',
            'lunch_end': '12:30',
            'afternoon_break_start': '14:30',
            'afternoon_break_end': '14:45',
            'classes': ['1'],
            'sections': 'A',
        })

        self.assertContains(response, 'Timetable generated successfully')
        saturday_periods = TimetablePeriod.objects.filter(day='Saturday')
        self.assertEqual(saturday_periods.count(), 2)
        self.assertEqual(
            saturday_periods.order_by('-period').first().end_time.strftime('%H:%M'),
            '10:00',
        )
        self.assertEqual(
            TimetableSettings.objects.get().saturday_end.strftime('%H:%M'),
            '10:00',
        )
        api_response = self.client.get(reverse('api_daily_timetable'), {
            'class_name': 'Class 1',
            'section': 'A',
            'date': '2026-11-28',
        })
        self.assertEqual(len(api_response.json()['periods']), 2)

    def test_saturday_defaults_to_periods_ending_by_1230(self):
        response = self.client.post(reverse('create_timetable'), {
            'school_start': '08:00',
            'school_end': '16:00',
            'working_days': '6',
            'periods': '8',
            'short_break_start': '10:00',
            'short_break_end': '10:15',
            'lunch_start': '12:00',
            'lunch_end': '12:30',
            'afternoon_break_start': '14:30',
            'afternoon_break_end': '14:45',
            'classes': ['1'],
            'sections': 'A',
        })

        self.assertContains(response, 'Timetable generated successfully')
        self.assertEqual(
            TimetablePeriod.objects.filter(day='Saturday').count(),
            4,
        )
        self.assertEqual(TimetablePeriod.objects.filter(day='Monday').count(), 8)
        self.assertLessEqual(
            TimetablePeriod.objects.filter(day='Saturday')
            .order_by('-period').first().end_time.strftime('%H:%M'),
            '12:30',
        )

        timetable_response = self.client.get(
            reverse('general_timetable'),
            {'class_name': 'Class 1', 'section': 'A'},
        )
        self.assertContains(timetable_response, 'Half day')
        self.assertContains(timetable_response, '08:00–09:00')
        self.assertContains(timetable_response, 'Half Day')
        self.assertContains(timetable_response, 'No lunch break')

    def test_saturday_schedule_uses_the_regular_period_slots_before_cutoff(self):
        response = self.client.post(reverse('create_timetable'), {
            'school_start': '08:00',
            'school_end': '16:00',
            'working_days': '6',
            'periods': '8',
            'short_break_start': '10:00',
            'short_break_end': '10:15',
            'lunch_start': '12:00',
            'lunch_end': '12:30',
            'afternoon_break_start': '14:30',
            'afternoon_break_end': '14:45',
            'classes': ['1'],
            'sections': 'A',
        })

        self.assertContains(response, 'Timetable generated successfully')
        self.assertEqual(TimetablePeriod.objects.filter(day='Saturday').count(), 4)
        final_saturday_period = TimetablePeriod.objects.filter(
            day='Saturday',
        ).order_by('-period').first()
        self.assertEqual(final_saturday_period.end_time.strftime('%H:%M'), '12:23')

        timetable_response = self.client.get(
            reverse('general_timetable'),
            {'class_name': 'Class 1', 'section': 'A'},
        )
        self.assertContains(timetable_response, 'Half Day')

    def test_saturday_override_exposes_full_day_periods_to_daily_api_and_editor(self):
        self.client.post(reverse('create_timetable'), {
            'school_start': '08:00',
            'school_end': '16:00',
            'working_days': '6',
            'periods': '8',
            'short_break_start': '10:00',
            'short_break_end': '10:15',
            'lunch_start': '12:00',
            'lunch_end': '12:30',
            'afternoon_break_start': '14:30',
            'afternoon_break_end': '14:45',
            'classes': ['1'],
            'sections': 'A',
        })
        api_url = reverse('api_daily_timetable')
        api_params = {
            'class_name': 'Class 1',
            'section': 'A',
            'date': '2026-11-28',
        }

        half_day_response = self.client.get(api_url, api_params)
        self.assertEqual(half_day_response.status_code, 200)
        self.assertEqual(len(half_day_response.json()['periods']), 4)

        toggle_response = self.client.post(reverse('toggle_saturday_full_day'), {
            **api_params,
            'is_full_day': 'true',
        })
        self.assertEqual(toggle_response.status_code, 200)
        self.assertTrue(SaturdayScheduleOverride.objects.get().is_full_day)

        full_day_response = self.client.get(api_url, api_params)
        self.assertEqual(len(full_day_response.json()['periods']), 8)
        self.assertTrue(full_day_response.json()['is_full_day'])
        self.assertEqual(
            full_day_response.json()['periods'][4]['start_time'],
            '12:23',
        )
        self.assertGreater(
            full_day_response.json()['periods'][4]['end_time'],
            '12:30',
        )

        editor_response = self.client.get(
            reverse('update_timetable'),
            {
                'class_name': 'Class 1',
                'section': 'A',
                'date': '2026-11-28',
            },
        )
        self.assertContains(editor_response, 'Convert Saturday to Half Day')
        self.assertContains(editor_response, 'Not assigned')

        save_response = self.client.post(reverse('update_timetable'), {
            'action': 'modify_period',
            'class_name': 'Class 1',
            'section': 'A',
            'day': 'Saturday',
            'date': '2026-11-28',
            'period': '8',
            'subject': 'Science',
            'teacher': str(Teacher.objects.get(email='science@example.com').pk),
        })
        self.assertContains(save_response, 'Period 8 updated successfully')
        afternoon_period = TimetablePeriod.objects.get(
            class_name='Class 1',
            section='A',
            day='Saturday',
            period=8,
        )
        self.assertEqual(afternoon_period.subject, 'Science')
        self.assertGreater(afternoon_period.end_time.strftime('%H:%M'), '12:30')

    def test_saturday_afternoon_period_cannot_be_edited_without_override(self):
        self.client.post(reverse('create_timetable'), {
            'school_start': '08:00',
            'school_end': '16:00',
            'working_days': '6',
            'periods': '8',
            'short_break_start': '10:00',
            'short_break_end': '10:15',
            'lunch_start': '12:00',
            'lunch_end': '12:30',
            'afternoon_break_start': '14:30',
            'afternoon_break_end': '14:45',
            'classes': ['1'],
            'sections': 'A',
        })

        response = self.client.post(reverse('update_timetable'), {
            'action': 'modify_period',
            'class_name': 'Class 1',
            'section': 'A',
            'day': 'Saturday',
            'date': '2026-11-28',
            'period': '5',
            'subject': 'Science',
        })

        self.assertContains(response, 'require the selected Saturday to be converted')
        self.assertFalse(TimetablePeriod.objects.filter(day='Saturday', period=5).exists())

    @override_settings(
        EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
        DEFAULT_FROM_EMAIL='admin@example.com',
    )
    def test_substitute_is_assigned_and_emailed(self):
        absent_teacher = Teacher.objects.get(email='math@example.com')
        substitute_teacher = Teacher.objects.get(email='math2@example.com')
        TimetablePeriod.objects.create(
            class_name='Class 1',
            section='A',
            day='Monday',
            period=1,
            subject='Mathematics',
            teacher=absent_teacher,
        )

        response = self.client.post(reverse('update_timetable'), {
            'action': 'substitute',
            'class_name': 'Class 1',
            'section': 'A',
            'period': '1',
            'date': '2026-11-23',
            'absent_teacher': str(absent_teacher.pk),
            'substitute_teacher': str(substitute_teacher.pk),
        })

        self.assertContains(response, 'notification sent')
        substitution = TeacherSubstitution.objects.get()
        self.assertEqual(substitution.substitute_teacher, substitute_teacher)
        self.assertEqual(substitution.subject, 'Mathematics')
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [substitute_teacher.email])
        self.assertIn('Class: Class 1', mail.outbox[0].body)
        self.assertIn('Period: 1', mail.outbox[0].body)

    def test_update_timetable_shows_assign_and_email_button_only(self):
        response = self.client.get(
            reverse('update_timetable'),
            {'class_name': 'Class 1', 'section': 'A'},
        )

        self.assertContains(response, 'Assign and Send Email')
        self.assertNotContains(response, 'Assign Without Email')

    def test_update_timetable_class_dropdown_has_class_10_not_class_0(self):
        response = self.client.get(reverse('update_timetable'))

        self.assertContains(response, 'value="Class 10"')
        self.assertNotContains(response, 'value="Class 0"')

    @override_settings(
        EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
        DEFAULT_FROM_EMAIL='admin@example.com',
    )
    @patch('core.views.send_mail', side_effect=OSError('SMTP unavailable'))
    def test_email_failure_is_reported_but_keeps_substitution_assignment(
        self,
        send_mail_mock,
    ):
        response = self.client.post(reverse('update_timetable'), {
            'action': 'substitute',
            'class_name': 'Class 1',
            'section': 'A',
            'period': '1',
            'date': '2026-11-23',
            'subject': 'Mathematics',
            'absent_teacher': str(Teacher.objects.get(email='math@example.com').pk),
            'substitute_teacher': str(Teacher.objects.get(email='math2@example.com').pk),
        })

        self.assertContains(response, 'email could not be sent')
        self.assertEqual(TeacherSubstitution.objects.count(), 1)
        send_mail_mock.assert_called_once()

    def test_substitution_rejects_a_teacher_busy_in_that_timetable_slot(self):
        absent_teacher = Teacher.objects.get(email='math@example.com')
        busy_teacher = Teacher.objects.get(email='math2@example.com')
        TimetablePeriod.objects.create(
            class_name='Class 2',
            section='A',
            day='Monday',
            period=1,
            subject='Mathematics',
            teacher=busy_teacher,
        )

        response = self.client.post(reverse('update_timetable'), {
            'action': 'substitute',
            'class_name': 'Class 1',
            'section': 'A',
            'period': '1',
            'date': '2026-11-23',
            'absent_teacher': str(absent_teacher.pk),
            'substitute_teacher': str(busy_teacher.pk),
        })

        self.assertContains(response, 'already assigned to another class')
        self.assertEqual(TeacherSubstitution.objects.count(), 0)

# Create your tests here.
