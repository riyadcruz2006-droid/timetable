from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0009_timetablesettings_afternoon_break_end_and_more'),
    ]

    operations = [
        migrations.AddField(
            model_name='teacher',
            name='class_name',
            field=models.CharField(blank=True, max_length=20),
        ),
        migrations.AddField(
            model_name='teacher',
            name='section',
            field=models.CharField(blank=True, max_length=20),
        ),
    ]
