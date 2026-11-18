from main.testing import TestCase


class FakeTest(TestCase):
    """
    Runs no checks. Creates and migrates the test database.

    CI (banjo-action `docker__migration_dummy_test`) runs:
    ./manage.py test --keepdb -v 2 main.tests.test_fake.FakeTest
    """

    def test_fake(self) -> None:
        pass
