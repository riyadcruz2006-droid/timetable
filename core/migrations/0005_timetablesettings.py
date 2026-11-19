from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0004_timetableperiod_teachersubstitution'),
    ]

    operations = [
        migrations.CreateModel(
            name='TimetableSettings',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('school_start', models.TimeField()),
                ('school_end', models.TimeField()),
                ('working_days', models.PositiveIntegerField()),
                ('periods_per_day', models.PositiveIntegerField()),
                ('short_break_start', models.TimeField()),
                ('short_break_end', models.TimeField()),
                ('lunch_start', models.TimeField()),
                ('lunch_end', models.TimeField()),
                ('classes', models.CharField(max_length=200)),
                ('sections', models.CharField(max_length=200)),
                ('created_at', models.DateTimeField(auto_now=True)),
            ],
        ),
    ]
