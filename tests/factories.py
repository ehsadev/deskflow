"""Test builders.

Plain functions rather than a factory library: the shapes are simple and an
extra dependency would not buy anything here.
"""

from __future__ import annotations

from django.utils import timezone

from apps.access.legacy import legacy_role_value
from apps.access.models import Role as AccessRole
from apps.accounts.models import User
from apps.organizations.models import Membership, Organization
from apps.organizations.roles import Role
from apps.organizations.services import create_organization
from apps.projects.models import Project, ProjectMembership
from apps.tasks.models import Task
from apps.tasks.services import create_task
from apps.teams.models import Team, TeamMembership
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


def organization_role(organization: Organization, key: str) -> AccessRole:
    """The organization-owned role instance for ``key``."""
    return AccessRole.objects.get(organization=organization, key=key)


def add_member(
    organization: Organization, user: User, role: str = Role.MEMBER
) -> Membership:
    """Create an internal membership directly (no service validation)."""
    role_instance = organization_role(organization, role)
    return Membership.objects.create(
        organization=organization,
        user=user,
        organization_role=role_instance,
        legacy_role=legacy_role_value(role_instance, scope_type="organization"),
        is_active=True,
    )


def add_project_member(
    project: Project, user: User, role: str = "project_contributor"
) -> ProjectMembership:
    """Create a project assignment directly, bypassing the service on purpose."""
    role_instance = organization_role(project.organization, role)
    return ProjectMembership.objects.create(
        project=project,
        user=user,
        role=role_instance,
        legacy_role=legacy_role_value(role_instance, scope_type="project"),
        is_active=True,
    )


def add_team_member(
    team: Team, user: User, role: str = "team_member"
) -> TeamMembership:
    """Create a team assignment directly, bypassing the service on purpose."""
    role_instance = organization_role(team.organization, role)
    return TeamMembership.objects.create(
        team=team,
        user=user,
        role=role_instance,
        legacy_role=legacy_role_value(role_instance, scope_type="team"),
        is_active=True,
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
