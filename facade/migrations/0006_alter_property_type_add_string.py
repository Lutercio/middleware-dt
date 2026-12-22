# Generated for RobAFIS ColonyAFIS Phase 1 (DTDL v3 string properties support)

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('facade', '0005_device_devicetype_created_by_backfill'),
    ]

    operations = [
        migrations.AlterField(
            model_name='property',
            name='type',
            field=models.CharField(
                choices=[
                    ('Boolean', 'Boolean'),
                    ('Integer', 'Integer'),
                    ('Double', 'Double'),
                    ('String', 'String'),
                ]
            ),
        ),
    ]
