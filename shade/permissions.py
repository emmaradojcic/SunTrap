from rest_framework.permissions import SAFE_METHODS, BasePermission


class IsOwnerOrReadOnly(BasePermission):
    """
    Anyone can read. Only the user who created something (or an admin) can
    edit or delete it. Spots imported from OpenStreetMap have no owner, so
    only admins can change those.
    """

    message = "You can only change things you created."

    def has_object_permission(self, request, view, obj):
        if request.method in SAFE_METHODS:
            return True
        user = request.user
        if not user.is_authenticated:
            return False
        return user.is_staff or obj.created_by_id == user.id
