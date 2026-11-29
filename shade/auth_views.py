"""
Account endpoints for the map page: who am I, log in, log out, create account.

They use Django's normal session login, so the browser keeps a session cookie.
Every request that changes something must carry the CSRF token, which stops
other websites from making requests on a logged-in user's behalf.
"""
from django.contrib.auth import authenticate, login, logout
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_protect, ensure_csrf_cookie
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import permissions, status
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle
from rest_framework.views import APIView

from .schema import BAD_INPUT, UserInfoSerializer
from .serializers import LoginSerializer, RegisterSerializer

TOO_MANY_TRIES = OpenApiResponse(description="More than 10 attempts in a minute from this address. Wait and try again.")


class AuthAttemptThrottle(AnonRateThrottle):
    """Limits password guessing: 10 login or sign-up attempts per minute per IP address."""

    scope = "auth"
    rate = "10/minute"


def user_info(user):
    if not user.is_authenticated:
        return {"authenticated": False, "username": None, "is_staff": False}
    return {"authenticated": True, "username": user.username, "is_staff": user.is_staff}


@method_decorator(ensure_csrf_cookie, name="dispatch")
class MeView(APIView):
    permission_classes = [permissions.AllowAny]

    @extend_schema(responses=UserInfoSerializer, summary="Who is logged in")
    def get(self, request):
        return Response(user_info(request.user))


@method_decorator(csrf_protect, name="dispatch")
class LoginView(APIView):
    permission_classes = [permissions.AllowAny]
    throttle_classes = [AuthAttemptThrottle]

    @extend_schema(request=LoginSerializer, responses={200: UserInfoSerializer, 400: BAD_INPUT, 429: TOO_MANY_TRIES},
                   summary="Log in")
    def post(self, request):
        serializer = LoginSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = authenticate(request, **serializer.validated_data)
        if user is None:
            return Response(
                {"detail": "That username and password don't match."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        login(request, user)
        return Response(user_info(user))


class LogoutView(APIView):
    permission_classes = [permissions.AllowAny]

    @extend_schema(request=None, responses=UserInfoSerializer, summary="Log out")
    def post(self, request):
        logout(request)
        return Response(user_info(request.user))


@method_decorator(csrf_protect, name="dispatch")
class RegisterView(APIView):
    permission_classes = [permissions.AllowAny]
    throttle_classes = [AuthAttemptThrottle]

    @extend_schema(request=RegisterSerializer, responses={201: UserInfoSerializer, 400: BAD_INPUT, 429: TOO_MANY_TRIES},
                   summary="Create an account")
    def post(self, request):
        serializer = RegisterSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.save()
        login(request, user)
        return Response(user_info(user), status=status.HTTP_201_CREATED)
