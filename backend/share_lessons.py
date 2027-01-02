"""Add what this computer learned to the lessons that come with the app: python -m backend.share_lessons

Only the form system, the kind of box and the way that worked are written. See `shareable`.
"""
import json

from .apply.lessons import SHARED, Lessons, shareable, shared

if __name__ == "__main__":
    found = shareable(Lessons().all(), shared())
    SHARED.write_text(json.dumps(found, indent=1) + "\n", encoding="utf-8")
    print(f"{len(found)} shared lessons in {SHARED.name}. Check the file, then commit it.")
