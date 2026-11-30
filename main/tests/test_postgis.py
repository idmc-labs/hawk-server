from django.contrib.gis.gdal import GDAL_VERSION
from django.contrib.gis.geos.libgeos import geos_version_tuple
from django.db import connection

from main.testing import TestCase


class PostgisTest(TestCase):
    def test_postgis_extension_is_installed(self) -> None:
        with connection.cursor() as cursor:
            cursor.execute("SELECT postgis_version()")
            row = cursor.fetchone()
        assert row is not None
        assert row[0].startswith("3.")

    def test_gdal_and_geos_libraries_load(self) -> None:
        assert GDAL_VERSION >= (3, 0)
        assert geos_version_tuple() >= (3, 0)
