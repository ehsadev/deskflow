"""API exception handling.

Domain services raise `django.core.exceptions.ValidationError`; the API must
translate that into a 400 with the same field-keyed shape DRF uses for
serializer errors so clients only learn one error format.
"""

from __future__ import annotations

from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import exception_handler


def api_exception_handler(exc, context):
    if isinstance(exc, DjangoValidationError):
        detail = getattr(exc, "message_dict", None) or {"detail": exc.messages}
        return Response(detail, status=status.HTTP_400_BAD_REQUEST)
    if isinstance(exc, DjangoPermissionDenied):
        return Response(
            {"detail": str(exc) or "Permission denied."},
            status=status.HTTP_403_FORBIDDEN,
        )
    return exception_handler(exc, context)
