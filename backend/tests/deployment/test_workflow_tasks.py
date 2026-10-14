"""Every task a workflow form offers has a branch that runs it.

⚠️ **THIS GUARDS THE MOST-REPEATED BUG IN THIS REPOSITORY'S HISTORY.** The shape
is two lists that have to agree and no code that makes them: §192 found the
third occurrence of it in `flows.py` alone — v2 and v3 absent from the fetch,
then absent from the printer, then the table flow absent from both — and §194
found a test that had pinned the broken half of exactly such a pair. `repair.yml`
has the same shape in YAML: a `choice` the form offers, and a `case` arm in a
shell script. Nothing connects them.

⚠️ **AND THE FAILURE IS EXPENSIVE RATHER THAN LOUD.** A missing arm falls to
`*) echo "unknown task"; exit 2`, which happens *after* a self-hosted runner has
picked the job up, so an operator reaching for a repair during an incident waits
in a queue to be told the task does not exist. It costs nothing to check here.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2].parent

#: The dispatchable workflows whose `task` input drives a `case`. `deploy.yml`
#: and `ci.yml` have no task menu; `publish-flows.yml` has a choice but no
#: `case` — it passes the value straight to the CLI, which is what
#: `test_publish_flows_names_the_flow_it_publishes` checks instead.
WORKFLOWS = ("repair.yml", "diagnose.yml")


def _load(name: str) -> dict:
    # ⚠️ `d[True]`, NOT `d["on"]`. YAML 1.1 reads a bare `on:` key as the
    # boolean true, so the trigger block of every GitHub workflow is keyed by
    # True once parsed. The same rule is why `repair.yml` quotes its `'on'`
    # and `'off'` choices — unquoted they would become booleans and reach the
    # shell as `True`.
    return yaml.safe_load((ROOT / ".github/workflows" / name).read_text())


def _arms(run: str) -> set[str]:
    return set(re.findall(r"^\s*([a-z][a-z0-9-]*)\)", run, re.M))


@pytest.mark.parametrize("name", WORKFLOWS)
def test_every_offered_task_has_a_case_arm(name):
    workflow = _load(name)
    inputs = workflow[True]["workflow_dispatch"]["inputs"]
    options = inputs["task"]["options"]

    job = next(iter(workflow["jobs"].values()))
    arms = _arms(job["steps"][0]["run"])

    missing = [option for option in options if option not in arms]
    assert not missing, (
        f"{name} offers {missing} on the form with no branch to run them — "
        "a dispatch would queue, start, and exit 2"
    )


@pytest.mark.parametrize("name", WORKFLOWS)
def test_no_case_arm_is_unreachable_from_the_form(name):
    """The other direction. An arm nobody can select is dead code that reads
    as a working feature — somebody will cite it as the way to do something."""
    workflow = _load(name)
    inputs = workflow[True]["workflow_dispatch"]["inputs"]
    options = set(inputs["task"]["options"])

    job = next(iter(workflow["jobs"].values()))

    # Only the arms of the `task` dispatch itself. Nested `case` statements on
    # other variables are not task arms, so compare against what the script
    # assigns a command for.
    run = job["steps"][0]["run"]
    arms = _arms(run)

    # ⚠️ NOT A STRICT EQUALITY, because a `case` on a *different* variable in
    # the same script would show up here. Anything that is not an option must
    # therefore be justified, and the only honest way to say that is a list.
    allowed_extra = {"true", "false", "on", "off"}
    stray = arms - options - allowed_extra
    assert not stray, (
        f"{name} has case arms {sorted(stray)} that the form cannot select"
    )


def test_the_dine_in_task_refuses_every_tenant_at_once():
    """⚠️ §196's SWITCH, AND THE REFUSAL IS THE POINT. `thumbnails` treats a
    blank restaurant_id as "every tenant" and that is right for a backfill.
    Dine-in charges a fee per sitting and changes what a diner is sent on
    scanning a QR, so a blank must refuse — the same rule `fulfilment` states
    for itself.
    """
    run = next(iter(_load("repair.yml")["jobs"].values()))["steps"][0]["run"]

    arm = run.split("dine-in)", 1)[1].split(";;", 1)[0]
    assert "it must never run over every tenant" in arm
    assert "exit 2" in arm


def test_the_dine_in_choice_is_strings_and_not_booleans():
    """⚠️ UNQUOTED, `on` AND `off` BECOME `True` AND `False` IN YAML 1.1, and
    GitHub would then interpolate `True` into the shell — which
    `app/dine_in/enable.py` refuses, by design, since it will not guess between
    "true", "1" and "yes". The refusal is correct and the dispatch would be
    unusable, so the quoting is load-bearing."""
    inputs = _load("repair.yml")[True]["workflow_dispatch"]["inputs"]
    choice = inputs["dine_in"]

    assert choice["options"] == ["on", "off"]
    assert all(isinstance(option, str) for option in choice["options"])
    assert isinstance(choice["default"], str)


def test_reads_live_in_diagnose_and_writes_in_repair():
    """⚠️ THE CONTRACT THAT MAKES `diagnose.yml` SAFE TO HAND TO ANYONE, in its
    own words: every task in it is read-only, and "anything that FIXES
    something belongs in its own workflow with its own approval". The dine-in
    pair is split along exactly that line — `status` reads, `set` writes."""
    diagnose = next(iter(_load("diagnose.yml")["jobs"].values()))["steps"][0]["run"]
    repair = next(iter(_load("repair.yml")["jobs"].values()))["steps"][0]["run"]

    assert "app.dine_in.enable status" in diagnose
    assert "app.dine_in.enable set" not in diagnose, (
        "a write in diagnose.yml makes that file's stated contract untrue"
    )
    assert "app.dine_in.enable set" in repair


# ----------------------------------------------------- the irreversible one


def test_publish_flows_names_the_flow_it_publishes():
    """⚠️ **THIS WORKFLOW COULD NOT PUBLISH ANYTHING FOR TWO WEEKS (§224).**

    `flows publish <id> --yes` used to publish EVERY draft on the account, so
    shipping dine-in would have taken `checkout_v3` live as a side effect — a
    flow deliberately held in draft. The CLI was given a mandatory flow name and
    a test for the refusal (`test_publishing_without_a_name_refuses`), and this
    file was never given an input to pass: the Publish step has exited 2 ever
    since, with no `|| true` to hide it. Last green run 2026-09-27.

    The pair that drifted is the CLI's signature and this YAML, and nothing
    connects them — the same shape as every other entry in this file. The cost
    was found the hard way: a tracker demoted to DRAFT on 2026-10-11 could not
    be republished by the only workflow that publishes.
    """
    from app.onboarding import flows

    doc = _load("publish-flows.yml")
    inputs = doc[True]["workflow_dispatch"]["inputs"]

    assert "flow" in inputs, "no input naming which flow to publish"
    offered = set(inputs["flow"]["options"])
    vocabulary = {label for label, _ in flows.FLOWS} | {flows.EVERY}
    assert offered == vocabulary, (
        "the form and the CLI disagree about what can be published"
    )

    # ⚠️ BOTH STEPS, because the dry run is the record of what the next step
    # made permanent. A dry run that refused while the publish went ahead would
    # put the wrong thing in the log for an irreversible act.
    runs = [
        step["run"]
        for step in doc["jobs"]["publish"]["steps"]
        if "flows publish" in step.get("run", "")
    ]
    assert len(runs) == 2, "expected a dry run and a publish"
    for run in runs:
        assert "inputs.flow" in run, (
            "a publish step that passes no flow name exits 2"
        )


def test_publish_flows_still_demands_the_typed_confirmation():
    """The guard that makes the choice above safe to add. Publishing is one-way,
    and §192's rule is that it is typed by a person who has read what they are
    about to make permanent."""
    doc = _load("publish-flows.yml")
    inputs = doc[True]["workflow_dispatch"]["inputs"]

    assert inputs["confirm"]["required"] is True
    refusals = [
        step["run"]
        for step in doc["jobs"]["publish"]["steps"]
        if "PUBLISH" in step.get("run", "") and "exit 1" in step.get("run", "")
    ]
    assert refusals, "nothing refuses a mistyped confirmation"


def test_a_config_change_can_be_deployed_without_a_code_commit():
    """⚠️ **`sync-secrets` RUNS INSIDE THE DEPLOY, AND THE DEPLOY NEEDED A PUSH
    (§238).** So pulling a changed Key Vault value onto the droplet meant
    committing something — and the tempting shortcut is a commit that changes
    nothing in order to move a secret, which is a deploy whose diff lies about
    why it happened. Flipping `DINER_PAYMENTS_ENABLED` is exactly that case.

    ⚠️ **AND IT IS STILL `main` ONLY.** A dispatch can name any branch and has
    no CI run behind it, so the job re-checks the ref — the same belt-and-braces
    the `workflow_run` path already uses, and for the sharper version of its
    reason: a filter too wide means `dev` reached production and nobody notices.
    """
    doc = _load("deploy.yml")
    triggers = {str(k) for k in doc[True]}

    assert "workflow_dispatch" in triggers, "a config change cannot be applied"
    assert "workflow_run" in triggers, "the push path must survive"

    condition = " ".join(doc["jobs"]["deploy"]["if"].split())
    assert "github.event_name == 'workflow_dispatch'" in condition
    assert "github.ref == 'refs/heads/main'" in condition, (
        "a dispatch must not be able to deploy a non-main ref"
    )
    assert "head_branch == 'main'" in condition, "the push path keeps its check"

    # The checkout has to work on both paths: CI's tested sha, or the ref the
    # dispatch names.
    ref = doc["jobs"]["deploy"]["steps"][0]["with"]["ref"]
    assert "workflow_run.head_sha" in ref and "github.sha" in ref
