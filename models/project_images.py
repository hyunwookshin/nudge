"""Pictures a project can show (licensed images in the public S3 bucket nudge-project-cards).

Each group is a file stem in images/project_cards/ (airport.png, airport_2.png, ...); uploads are
resized to project-cards/full/<name>.jpg (1200 px) and project-cards/thumb/<name>.jpg (400 px).
"""
import re

BASE_URL = "https://nudge-project-cards.s3.us-east-2.amazonaws.com/project-cards"

# Every uploaded picture. A group is the name without its _N suffix (road_trip_5 -> road_trip), so a
# new picture only needs its name added here (after uploading it).
NAMES = [
    "airport", "airport_2", "airport_3",
    "road_trip", "road_trip_2", "road_trip_3", "road_trip_4", "road_trip_5",
    "form", "form_2", "form_3",
    "food", "food_2",
    "meeting", "meeting_2", "meeting_3", "meeting_4",
    "presentation", "presentation_2",
    "working", "working_2", "working_3",
    "christmas", "christmas_2",
]
GROUPS = {}
for _name in NAMES:
    GROUPS.setdefault(re.sub(r"_\d+$", "", _name), []).append(_name)

# project type -> its groups; GENERAL is offered to every project
TYPE_GROUPS = {
    "trip": ["airport"],
    "car": ["road_trip"],
    "document": ["form"],
    "food": ["food"],
    "meeting": ["meeting"],
    "presentation": ["presentation"],
}
GENERAL = ["working", "christmas"]

ALL = {name for names in GROUPS.values() for name in names}


def entry(name):
    return {"name": name, "url": f"{BASE_URL}/full/{name}.jpg", "thumb": f"{BASE_URL}/thumb/{name}.jpg"}


def for_type(project_type):
    """The pictures to offer a project of this type: its own first, then the general ones."""
    groups = TYPE_GROUPS.get(project_type or "", []) + GENERAL
    return [entry(name) for group in groups for name in GROUPS[group]]


def url(name):
    return entry(name)["url"] if name in ALL else ""
