"""Test-suite bootstrap.

``django.test.Client.force_login`` means "this request is authenticated". Since
Phase 6 that is not quite enough: a real sign-in also writes the per-organization
``authorization_versions`` map (``DeskFlowLoginView`` → ``establish_authorization_versions``),
and the middleware, the resolver and the API permission class correctly treat a
membership without a current entry as stale (design §12 step 2, §9.5).

The patch makes the test double match the production flow rather than weakening
the gate for tests. A test that wants a stale session mutates or removes the map
explicitly, which is also what an operator-visible mismatch looks like.
"""

from __future__ import annotations

from django.test import Client as _DjangoClient

_django_force_login = _DjangoClient.force_login


def _force_login_with_authorization_versions(self, user, backend=None):
    _django_force_login(self, user, backend)
    from apps.organizations.session import establish_authorization_versions

    session = self.session
    establish_authorization_versions(session, user)
    session.save()


if not getattr(_django_force_login, "_deskflow_authorization_versions", False):
    _force_login_with_authorization_versions._deskflow_authorization_versions = True
    _DjangoClient.force_login = _force_login_with_authorization_versions
