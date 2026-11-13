"""Test builders.

Plain functions rather than a factory library: the shapes are simple and an
extra dependency would not buy anything here.
"""

from __future__ import annotations

from django.utils import timezone

from apps.accounts.models import User
from apps.organizations.models import Membership, Organization
from apps.organizations.roles import Role
from apps.organizations.services import create_organization
from apps.projects.models import Project
from apps.tasks.models import Task
from apps.tasks.services import create_task
from apps.tickets.models import Ticket
from apps.tickets.services import create_ticket

PASSWORD = "DeskFlow-test-pass-9284"


def make_user(
    email: str, *, password: str = PASSWORD, verified: bool = True, **extra
) -> User:
    extra.setdefault("email_verified_at", timezone.now() if verified else None)
    return User.objects.create_user(email=email, password=password, **extra)


def make_org(name: str, owner: User) -> Organization:
    return create_organization(name=name, description="", owner=owner)


def add_member(
    organization: Organization, user: User, role: str = Role.MEMBER
) -> Membership:
    return Membership.objects.create(
        organization=organization, user=user, role=role, is_active=True
    )


def make_project(
    organization: Organization, creator: User, name: str = "Platform"
) -> Project:
    project = Project(organization=organization, name=name, created_by=creator)
    project.full_clean()
    project.save()
    return project


def make_task(
    organization: Organization,
    project: Project,
    actor: User,
    *,
    title: str = "Fix the thing",
    assignee: User | None = None,
) -> Task:
    return create_task(
        organization=organization,
        project=project,
        title=title,
        actor=actor,
        assignee=assignee,
    )


def make_ticket(
    organization: Organization,
    requester: User,
    *,
    subject: str = "Printer is on fire",
    assignee: User | None = None,
) -> Ticket:
    return create_ticket(
        organization=organization,
        requester=requester,
        subject=subject,
        assignee=assignee,
    )
