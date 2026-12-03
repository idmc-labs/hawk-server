def _mask(value: str, keep: int) -> str:
    # Keep up to `keep` leading characters, but always mask at least one.
    kept = max(0, min(keep, len(value) - 1))
    return value[:kept] + "*" * (len(value) - kept)


def mask_email(email: str) -> str:
    """Mask an email address for display to other users, keeping its length.

    The local part keeps its first two characters, the domain its first character and the
    part after its last dot. Every masked part keeps at least one `*`, so a one-character
    local part becomes `*`. Subdomains are masked with the rest of the domain. A value
    without `@` is masked like a local part.

    `ayersmith@togglecorp.com` -> `ay*******@t*********.com`
    `ab@mail.example.co.uk` -> `a*@m**************.uk`
    """
    local, at, domain = email.rpartition("@")
    if not at:
        return _mask(email, keep=2)
    name, dot, suffix = domain.rpartition(".")
    if not dot:
        return f"{_mask(local, keep=2)}@{_mask(domain, keep=1)}"
    return f"{_mask(local, keep=2)}@{_mask(name, keep=1)}.{suffix}"
