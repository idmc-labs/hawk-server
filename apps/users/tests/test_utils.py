import pytest

from apps.users.utils import mask_email


@pytest.mark.parametrize(
    ("email", "masked"),
    [
        ("ayersmith@togglecorp.com", "ay*******@t*********.com"),
        ("abc@example.org", "ab*@e******.org"),
        # Each part keeps at least one `*`.
        ("ab@example.com", "a*@e******.com"),
        ("a@x.io", "*@*.io"),
        # Subdomains are masked with the domain; the part after the last dot stays.
        ("ab@mail.example.co.uk", "a*@m**************.uk"),
        # No dot in the domain: no suffix to keep.
        ("admin@localhost", "ad***@l********"),
        # The last `@` splits local part and domain.
        ('"a@b"@example.com', '"a***@e******.com'),
        # Not an email: masked like a local part.
        ("not-an-email", "no**********"),
        ("x", "*"),
        ("", ""),
        ("@example.com", "@e******.com"),
    ],
)
def test_mask_email(email: str, masked: str) -> None:
    assert mask_email(email) == masked
    assert len(mask_email(email)) == len(email)
