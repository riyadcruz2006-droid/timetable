from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0006_timetablesettings_saturday_end_and_more'),
    ]

    operations = [
        migrations.AlterField(
            model_name='timetablesettings',
            name='saturday_half_day',
            field=models.BooleanField(default=True),
        ),
        migrations.CreateModel(
            name='SaturdayScheduleOverride',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('date', models.DateField()),
                ('class_name', models.CharField(max_length=20)),
                ('section', models.CharField(max_length=20)),
                ('is_full_day', models.BooleanField(default=False)),
            ],
            options={
                'ordering': ('-date', 'class_name', 'section'),
                'unique_together': {('date', 'class_name', 'section')},
            },
        ),
    ]
