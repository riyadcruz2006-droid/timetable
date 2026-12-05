
from django.contrib import admin
from django.contrib.auth.admin import UserAdmin
from .models import (
    CustomUser,
    Teacher,
    TimetablePeriod,
    TeacherSubstitution,
    TimetableSettings,
    SaturdayScheduleOverride,
)


@admin.register(CustomUser)
class CustomUserAdmin(UserAdmin):

    fieldsets = UserAdmin.fieldsets + (
        ('School Role', {'fields': ('role',)}),
    )

    add_fieldsets = UserAdmin.add_fieldsets + (
        ('School Role', {'fields': ('role',)}),
    )

    list_display = ('username', 'email', 'role', 'is_staff')
@admin.register(Teacher)
class TeacherAdmin(admin.ModelAdmin):
    list_display = (
        'teacher_id',
        'full_name',
        'email',
        'phone',
        'department',
        'subjects',
        'class_name',
        'section',
    )
    search_fields = ('teacher_id', 'full_name', 'department')


@admin.register(TimetablePeriod)
class TimetablePeriodAdmin(admin.ModelAdmin):
    list_display = ('class_name', 'section', 'day', 'period', 'subject', 'teacher')
    list_filter = ('class_name', 'section', 'day')


@admin.register(TeacherSubstitution)
class TeacherSubstitutionAdmin(admin.ModelAdmin):
    list_display = (
        'date',
        'class_name',
        'section',
        'period',
        'absent_teacher',
        'substitute_teacher',
    )
    list_filter = ('date', 'class_name', 'section')


@admin.register(TimetableSettings)
class TimetableSettingsAdmin(admin.ModelAdmin):
    list_display = (
        'working_days',
        'periods_per_day',
        'school_start',
        'school_end',
        'created_at',
    )


@admin.register(SaturdayScheduleOverride)
class SaturdayScheduleOverrideAdmin(admin.ModelAdmin):
    list_display = ('date', 'class_name', 'section', 'is_full_day')
    list_filter = ('date', 'class_name', 'section', 'is_full_day')