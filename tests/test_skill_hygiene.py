"""Skills keep methods for real tasks, not chat fragments.

The PC's skills.json had held replies like "Try again", "yes i have everything i think",
"open it for me please" and "I own Acne Fibernet." Their words then matched unrelated
requests and pulled the wrong steps in. is_task gates what is saved; old junk is pruned on load.
"""

from __future__ import annotations

import json

import pytest

from jarvis.journal import Skills, is_task

TASKS = ["trim the clip on the timeline and add captions", "take a screenshot and save it",
         "open Notepad and type my address", "back up everything to the external drive",
         "scan my own network ACME_FiberNet",
         # politeness or a discourse word in front of a request is still a request
         "please play the wordle", "ok open Notepad and type hello", "right, convert the video to mp4",
         "stop the music and close Spotify"]
FRAGMENTS = ["Try again", "yes i have everything i think", "open it for me please",
             "ok", "sure, go ahead", "no", "thanks", "again please"]


@pytest.mark.parametrize("ask", TASKS)
def test_real_tasks_are_kept(ask):
    assert is_task(ask)


@pytest.mark.parametrize("ask", FRAGMENTS)
def test_chat_fragments_are_rejected(ask):
    assert not is_task(ask)


def test_learn_skips_a_fragment_even_with_steps(tmp_path):
    sk = Skills(tmp_path / "skills.json")
    assert sk.learn("yes i have everything i think", ["lab_status()", "wifi_scan(...)"]) is None
    assert sk.learn("scan my own wifi ACME_FiberNet", ["lab_status()", "wifi_scan(...)"]) is not None
    assert len(sk.items) == 1


def test_old_junk_is_pruned_on_load(tmp_path):
    p = tmp_path / "skills.json"
    before = json.dumps([
        {"ask": "Try again", "words": ["try", "again"], "steps": ["a", "b"], "ok": 1, "last": 1.0},
        {"ask": "open Notepad and type my address", "words": ["open", "notepad", "type", "address"],
         "steps": ["open_app(...)", "type_text(...)"], "ok": 1, "last": 3.0},
    ])
    p.write_text(before, encoding="utf-8")
    sk = Skills(p)
    assert [s["ask"] for s in sk.items] == ["open Notepad and type my address"]
    assert json.loads(p.read_text(encoding="utf-8")) == sk.items  # the cleaned list was written back
    assert (tmp_path / "skills.json.bak").read_text(encoding="utf-8") == before  # and the old one kept


def test_a_clean_file_is_left_alone(tmp_path):
    p = tmp_path / "skills.json"
    before = json.dumps([{"ask": "open Notepad and type my address", "words": ["open", "notepad", "type", "address"],
                          "steps": ["open_app(...)", "type_text(...)"], "ok": 1, "last": 3.0}])
    p.write_text(before, encoding="utf-8")
    Skills(p)
    assert p.read_text(encoding="utf-8") == before and not (tmp_path / "skills.json.bak").exists()


# Permission to test a target is the user's to give each time. It is never a remembered step.

def test_permission_steps_are_never_part_of_a_method(tmp_path):
    sk = Skills(tmp_path / "skills.json")
    skill = sk.learn("scan my home network for open ports", [
        "authorize_target(kind='network', target='192.168.1.0/24', basis='owned')",
        "lab_status()", "nmap_scan(target='192.168.1.0/24', options='-sn')", "revoke_authorization(id=3)"])
    assert skill["steps"] == ["lab_status()", "nmap_scan(target='192.168.1.0/24', options='-sn')"]


def test_a_method_that_was_mostly_permission_is_not_kept(tmp_path):
    sk = Skills(tmp_path / "skills.json")
    assert sk.learn("I own the Acne Fibernet network", [
        "list_authorizations()", "authorize_target(kind='wifi', target='Acne Fibernet', own_network=True) x2"]) is None
    assert sk.items == []


def test_saved_permission_steps_are_removed_on_load(tmp_path):
    p = tmp_path / "skills.json"
    p.write_text(json.dumps([
        {"ask": "I own Acne Fibernet.", "words": ["own", "acne", "fibernet"], "ok": 1, "last": 1.0,
         "steps": ["list_authorizations()", "authorize_target(kind='wifi', target='Acne Fibernet')"]},
        {"ask": "check my router for open ports", "words": ["check", "router", "open", "ports"], "ok": 2, "last": 2.0,
         "steps": ["authorize_target(kind='host', target='192.168.1.1')", "lab_status()", "nmap_scan(target='192.168.1.1')"]},
    ]), encoding="utf-8")
    sk = Skills(p)
    assert [s["ask"] for s in sk.items] == ["check my router for open ports"]
    assert sk.items[0]["steps"] == ["lab_status()", "nmap_scan(target='192.168.1.1')"] and sk.items[0]["ok"] == 2
    assert "authorize_target" not in p.read_text(encoding="utf-8")


def test_a_broken_skills_file_does_not_stop_jarvis(tmp_path):
    p = tmp_path / "skills.json"
    p.write_text(json.dumps({"not": "a list"}), encoding="utf-8")
    assert Skills(p).items == []
    p.write_text(json.dumps(["text", {"ask": "open Notepad and type my address", "steps": ["a()", "b()"],
                                      "words": ["open", "notepad"], "ok": 1, "last": 1.0}]), encoding="utf-8")
    assert [s["ask"] for s in Skills(p).items] == ["open Notepad and type my address"]
