import logging

from django.utils import timezone

from .api import Api
from .api import ApiUnavailable
from .models import Course
from .models import PrivilegeLevel
from .models import UserCourses

try:
    from yvideo import secret_settings
except ImportError:
    from yvideo import secret_settings_template as secret_settings

logger = logging.getLogger(__name__)


def log_error(error_message, error_info={}, exception=None):
    """
    Writes an error to the specified error log path. Includes datetime error is reported and
    which function generated the error. If a python exception is provided, this is also logged.
    """
    error_time = timezone.now()
    logger.error(
        f"{error_message}\nTime: {error_time}\nError information: {error_info}\n" + ""
        if exception is None
        else f"Exception: {exception}\n\n"
    )


def get_or_create_course(course, yearterm):
    """
    Takes an enrollment record as returned by `Api.get_student_enrollments`.
    Returns the pre-existing or newly created `Course`, or None on error.
    """
    try:
        course_obj, _ = Course.objects.get_or_create(
            dept=course["teaching_area"],
            catalog_number=course["catalog_number"] + course["catalog_suffix"],
            section_number=course["section_number"],
            yearterm=yearterm,
        )
    except Exception as e:
        log_error(
            "An error occurred while getting or creating a course",
            {"course_info": course, "yearterm": yearterm},
            e,
        )
        return None
    return course_obj


def create_user_course_association(user, course):
    """
    Check if there is already a user-course association. If an association
    exists or if one was created, return True. If an error occured, return False
    """
    try:
        associations = list(
            UserCourses.objects.filter(user_id=user.id, course_id=course.id)
        )
    except Exception as e:
        log_error(
            "An error occurred while filtering UserCourses objects",
            {"user": user, "course": course},
            e,
        )
        return False
    try:
        if not associations:
            UserCourses.objects.create(user_id=user.id, course_id=course.id)
    except Exception as e:
        log_error(
            "An error occurred while associating a user with a course",
            {"user": user, "course": course},
            e,
        )
        return False
    return True


def is_withdrawn(enrollment_record):
    """The API marks a dropped enrollment with a withdraw_flag of "Y"."""
    return str(enrollment_record.get("withdraw_flag", "")).strip().upper() == "Y"


def sync_term_enrollment(user, yearterm, enrollment_records):
    """Make this user's course associations for one term match `enrollment_records`.

    Courses that are no longer returned are dropped, since course-derived playlist
    access is supposed to follow current enrollment. `enrollment_records` must be a
    list the API actually returned; callers check for a failed lookup first, because
    revoking on one would lock a student out whenever the API is unreachable.
    Returns False if any record could not be recorded, in which case nothing is
    revoked either -- a partial list is indistinguishable from a set of drops.
    """
    succeeded = True
    enrolled_course_ids = set()
    for record in enrollment_records:
        if is_withdrawn(record):
            continue
        course = get_or_create_course(record, yearterm)
        if course is None:
            succeeded = False
            continue
        if create_user_course_association(user, course):
            enrolled_course_ids.add(course.id)
        else:
            succeeded = False

    if not succeeded:
        return False

    UserCourses.objects.filter(user=user, course__yearterm=yearterm).exclude(
        course_id__in=enrolled_course_ids
    ).delete()
    return True


def apply_byu_records(user):
    """Bring this user's account in line with BYU's records.

    Only faculty, students, whitelisted admins with a BYU record, and anyone
    already given access by hand may use the app. For them, the account is saved
    and their course enrollments synced, and the enrollment sync result is
    returned. For anyone else, nothing is saved and None is returned. Raises
    ApiUnavailable if BYU's APIs don't answer, leaving the account untouched.
    """
    api = Api()
    is_whitelist_admin = user.username in getattr(
        secret_settings, "ADMIN_BYUID_WHITELIST", []
    )
    worker_id = api.get_worker_id_from_byu_id(user.username)
    if worker_id is None:
        raise ApiUnavailable("Could not look up this user's worker ID.")
    worker = api.get_worker_summary(worker_id, user.username) if worker_id else None
    is_faculty = bool(worker and worker["is_faculty"])
    # Faculty who also hold a student job (common for adjuncts) must stay
    # instructors, so their student record is never consulted.
    student = None if is_faculty else api.get_student_summary(user.username)

    if not (
        is_faculty
        or student
        or (is_whitelist_admin and worker)
        or user.has_hand_granted_access
    ):
        return None

    if student:
        user.first_name = student["first_name"]
        user.last_name = student["last_name"]
        user.netid = student["net_id"]
    elif worker:
        user.first_name = worker["first_name"]
        user.last_name = worker["last_name"]
        user.netid = api.get_net_id_from_worker_id(worker_id) or user.netid

    user.privilege_level = (
        PrivilegeLevel.INSTRUCTOR if is_faculty else PrivilegeLevel.STUDENT
    )
    if is_whitelist_admin:
        user.is_staff = True
        user.is_superuser = True
    elif is_faculty and worker["is_odh_employee"]:
        user.is_staff = True
    user.save()
    return update_user_enrollment(user)


def update_user_enrollment(user):
    """
    Update's a user's enrolled courses for the current semester. If the semester
    is 2 weeks or less away from ending, this method will also get the student's
    enrollments for the next semester. If there is an error getting the student's
    enrollments for the current or next semesters, this is noted in the return
    object. A result message is also provided in the result object describing
    what happened and what the user can expect to see.
    """
    update_result = {
        "is_current_sem_updated": False,
        "is_next_sem_updated": False,
        "result_message": "Failed to update user enrollment",
    }
    # The enrollments endpoint is keyed on netid; username holds the BYU ID.
    if not user.netid:
        update_result["result_message"] = "Unknown user"
        return update_result
    # get the current yearterm
    # get courses for the current yearterm
    # if the yearterm is close to ending, get courses for the next yearterm too
    api = Api()
    current_yearterm_lookup = api.get_current_year_term()
    current_yearterm = current_yearterm_lookup["yearterm"]
    next_yearterm = api.calculate_next_year_term(current_yearterm)

    current_user_enrollments = api.get_student_enrollments(user.netid, current_yearterm)

    updated_current_sem_correctly = True
    if current_user_enrollments is None:
        updated_current_sem_correctly = False
    else:
        updated_current_sem_correctly = sync_term_enrollment(
            user, current_yearterm, current_user_enrollments
        )

    updated_next_sem_correctly = True
    if current_yearterm_lookup["is_two_weeks_from_end"]:
        next_yearterm_courses = api.get_student_enrollments(user.netid, next_yearterm)

        if next_yearterm_courses is None:
            updated_next_sem_correctly = False
        else:
            updated_next_sem_correctly = sync_term_enrollment(
                user, next_yearterm, next_yearterm_courses
            )

    result_message = ""
    if not updated_current_sem_correctly or not updated_next_sem_correctly:
        result_message = "Failed to update the "
        result_message += (
            "current semester's " if not updated_current_sem_correctly else ""
        )
        result_message += (
            "and "
            if not updated_current_sem_correctly and not updated_next_sem_correctly
            else ""
        )
        result_message += "next semester's " if not updated_next_sem_correctly else ""
        result_message += "enrollment correctly. Some courses may be missing, and you may see previously enrolled courses."

    update_result["is_current_sem_updated"] = updated_current_sem_correctly
    update_result["is_next_sem_updated"] = updated_next_sem_correctly
    update_result["result_message"] = result_message
    return update_result
