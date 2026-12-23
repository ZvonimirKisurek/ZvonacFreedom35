import yaml

from jobradar.config import Blockers

BLOCK = """
hard: ["US security clearance required"]
soft:
  - {match: "German C1+ spoken required", cap: 55, label: "German spoken fluency required"}
  - {match: "construction/facilities/HVAC/SCADA/clinical trial RTSM", cap: 35, label: "domain mismatch"}
  - {match: "frequent on-site (weekly/daily) in EU", cap: 55, label: "frequent on-site"}
  - {match: "On-site outside EU with no remote option", cap: 40, label: "outside EU"}
  - {match: "mandatory payroll/HR implementation experience", cap: 50, label: "payroll/HR domain mandatory"}
  - {match: "top-tier consulting/PE/MBB required", cap: 65, label: "consulting/PE filter"}
  - {match: "junior/associate with no senior scope", cap: 45, label: "junior scope"}
  - {match: "Heavy travel", cap: 60, label: "travel"}
"""


def test_blockers_without_rule_names_are_still_enforced():
    blockers = Blockers.model_validate(yaml.safe_load(BLOCK))
    assert [b.rule for b in blockers.soft] == [
        "german_fluency", "industry", "frequent_onsite", "outside_eu", "payroll", "top_consulting", "junior", None]  # fmt: skip
