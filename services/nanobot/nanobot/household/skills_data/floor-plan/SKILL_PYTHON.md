```python
# One implementation: plan.py. This is only the door the runner uses when the
# skill arrives as action JSON instead of the exec form in SKILL.md.
import json, os, sys

_DIR = os.environ.get("FLOOR_PLAN_SKILL_DIR", "/app/nanobot/household/skills_data/floor-plan")
if _DIR not in sys.path:
    sys.path.insert(0, _DIR)
import plan


def draw(**request):
    """The same request SKILL.md documents."""
    try:
        return plan.run(request)
    except plan.PlanError as e:
        return {"error": str(e)}
```
