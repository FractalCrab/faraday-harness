

from faraday_harness.core.approvals import ApprovalPolicy, parse_decision


def test_parse_decision():
    assert parse_decision("y") == ("yes", "")
    assert parse_decision("YES") == ("yes", "")
    assert parse_decision("a") == ("always", "")
    assert parse_decision("always") == ("always", "")
    assert parse_decision("") == ("no", "")
    assert parse_decision("n") == ("no", "")
    assert parse_decision("use pytest -q instead") == ("no", "use pytest -q instead")


def test_approval_policy_grants_and_boundaries():
    policy = ApprovalPolicy(auto_edit=True)
    # Edits inside root are auto-approved under --auto-edit, outside root still prompt
    assert not policy.needs_approval(True, "edit", {"path": "a.py"}, outside=False)
    assert policy.needs_approval(True, "edit", {"path": "../a.py"}, outside=True)
    assert not policy.can_remember("edit", outside=True)
    assert policy.can_remember("shell", outside=False)

    # Simple shell command remembers its executable prefix; chained command remembers exact only
    assert policy.needs_approval(True, "shell", {"command": "pytest tests/"}, outside=False)
    policy.remember("shell", {"command": "pytest tests/"}, outside=False)
    assert not policy.needs_approval(True, "shell", {"command": "pytest -q"}, outside=False)
    # Chained command with same prefix still requires approval!
    assert policy.needs_approval(True, "shell", {"command": "pytest && rm -rf /"}, outside=False)

    policy.remember("shell", {"command": "echo a && echo b"}, outside=False)
    assert not policy.needs_approval(True, "shell", {"command": "echo a && echo b"}, outside=False)
    assert policy.needs_approval(True, "shell", {"command": "echo c"}, outside=False)
