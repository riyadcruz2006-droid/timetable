from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0007_saturdayscheduleoverride'),
    ]

    operations = [
        migrations.AddField(
            model_name='timetablesettings',
            name='period_duration_minutes',
            field=models.PositiveIntegerField(blank=True, null=True),
        ),
    ]
