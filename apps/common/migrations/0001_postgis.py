from django.contrib.postgres.operations import CreateExtension
from django.db import migrations


class Migration(migrations.Migration):
    """Enables PostGIS. Migrations that add geometry fields depend on this one."""

    initial = True

    dependencies = []

    operations = [
        CreateExtension("postgis"),
    ]
