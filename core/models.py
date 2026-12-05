
from django.contrib.auth.models import AbstractUser
from django.db import models


class CustomUser(AbstractUser):

    ROLE_CHOICES = [
        ('PRINCIPAL', 'Principal'),
        ('VICE_PRINCIPAL', 'Vice Principal'),
    ]

    role = models.CharField(
        max_length=20,
        choices=ROLE_CHOICES,
        default='VICE_PRINCIPAL'
    )

    def __str__(self):
        return f"{self.username} - {self.role}"
class Teacher(models.Model):
    teacher_id = models.CharField(
    max_length=20,
    unique=True,
    blank=True,
    null=True
)
    full_name = models.CharField(max_length=100)
    email = models.EmailField(unique=True)
    phone = models.CharField(max_length=15)
    department = models.CharField(max_length=100)
    subjects = models.CharField(max_length=200)
    class_name = models.CharField(max_length=20, blank=True)
    section = models.CharField(max_length=20, blank=True)

    def __str__(self):
        return self.full_name


class TimetablePeriod(models.Model):
    class_name = models.CharField(max_length=20)
    section = models.CharField(max_length=20)
    day = models.CharField(max_length=20)
    period = models.PositiveIntegerField()
    subject = models.CharField(max_length=100)
    teacher = models.ForeignKey(
        Teacher,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='timetable_periods'
    )
    start_time = models.TimeField(null=True, blank=True)
    end_time = models.TimeField(null=True, blank=True)

    class Meta:
        unique_together = ('class_name', 'section', 'day', 'period')
        ordering = ('day', 'period')

    def __str__(self):
        return f"{self.class_name} {self.section} - {self.day} P{self.period}"


class TeacherSubstitution(models.Model):
    date = models.DateField()
    class_name = models.CharField(max_length=20)
    section = models.CharField(max_length=20)
    period = models.PositiveIntegerField()
    absent_teacher = models.ForeignKey(
        Teacher,
        on_delete=models.CASCADE,
        related_name='absences'
    )
    substitute_teacher = models.ForeignKey(
        Teacher,
        on_delete=models.CASCADE,
        related_name='substitutions'
    )
    subject = models.CharField(max_length=100, blank=True)

    class Meta:
        ordering = ('-date', 'period')

    def __str__(self):
        return f"{self.date} P{self.period}: {self.substitute_teacher}"


class TimetableSettings(models.Model):
    school_start = models.TimeField()
    school_end = models.TimeField()
    working_days = models.PositiveIntegerField()
    periods_per_day = models.PositiveIntegerField()
    period_duration_minutes = models.PositiveIntegerField(null=True, blank=True)
    saturday_half_day = models.BooleanField(default=True)
    saturday_end = models.TimeField(null=True, blank=True)
    saturday_periods = models.PositiveIntegerField(null=True, blank=True)
    short_break_start = models.TimeField()
    short_break_end = models.TimeField()
    lunch_start = models.TimeField()
    lunch_end = models.TimeField()
    afternoon_break_start = models.TimeField(null=True, blank=True)
    afternoon_break_end = models.TimeField(null=True, blank=True)
    classes = models.CharField(max_length=200)
    sections = models.CharField(max_length=200)
    created_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.working_days}-day, {self.periods_per_day} periods"


class SaturdayScheduleOverride(models.Model):
    date = models.DateField()
    class_name = models.CharField(max_length=20)
    section = models.CharField(max_length=20)
    is_full_day = models.BooleanField(default=False)

    class Meta:
        unique_together = ('date', 'class_name', 'section')
        ordering = ('-date', 'class_name', 'section')

    def __str__(self):
        schedule_type = 'Full Day' if self.is_full_day else 'Half Day'
        return f"{self.date} {self.class_name} {self.section} - {schedule_type}"