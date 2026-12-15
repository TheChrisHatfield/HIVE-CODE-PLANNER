"""The extension's page scripts, run in jsdom (spec browser-extension).

Skipped unless Node and jsdom are available. Point HIVE_JSDOM_PATH at a node_modules folder that has jsdom.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

CASES = Path(__file__).parent / "js" / "adapters_cases.js"


def _node_env() -> dict | None:
    node = shutil.which("node")
    if not node:
        return None
    env = dict(os.environ)
    extra = os.environ.get("HIVE_JSDOM_PATH")
    if extra:
        env["NODE_PATH"] = extra + os.pathsep + env.get("NODE_PATH", "")
    probe = subprocess.run([node, "-e", "require('jsdom')"], env=env, capture_output=True)
    return env if probe.returncode == 0 else None


@pytest.fixture(scope="module")
def results() -> dict:
    env = _node_env()
    if env is None:
        pytest.skip("Node with jsdom is not available (set HIVE_JSDOM_PATH)")
    run = subprocess.run(["node", str(CASES)], env=env, capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout)


def _roles(result: dict) -> list[str]:
    return [role for role, _ in result["turns"]]


def test_named_sites_use_their_adapter(results):
    assert results["claude"]["strategy"] == "adapter:claude"
    assert results["claude"]["turns"] == [["user", "Hi"], ["assistant", "Hello **you**"]]
    assert results["gemini"]["strategy"] == "adapter:gemini"
    assert results["gemini"]["turns"] == [["user", "q1"], ["assistant", "a1"]]  # hidden labels and buttons gone
    assert results["chatgpt"]["strategy"] == "adapter:chatgpt"
    assert _roles(results["chatgpt"]) == ["user", "assistant"]


def _lines(markdown: str) -> list[str]:
    return [line for line in markdown.split("\n") if line.strip() and not line.startswith("> ")]


def test_chatgpt_full_export_reads_the_visible_branch_only(results):
    for key in ("gpt_share", "gpt_conversation"):
        run = results[key]
        assert run["source"] == "ChatGPT backend API (full conversation)" and run["partial"] is False, key
        assert run["title"] == "Trip plan"
        text = "\n".join(_lines(run["markdown"]))
        assert "Plan a trip to Lisbon" in text and "Three days works. Book early." in text  # citation marker gone
        assert "[Image: file-service://img1]" in text and "```py\nprint(1)\n```" in text
        for hidden in ("private reasoning", "search", "abandoned branch", "citeturn"):
            assert hidden not in text, f"{hidden!r} leaked into {key}"
    assert results["gpt_share"]["calls"] == [{"url": "/backend-api/share/abc-123", "auth": None}]  # a share needs no token


def test_chatgpt_conversation_uses_the_token_and_tries_the_next_endpoint(results):
    calls = results["gpt_conversation"]["calls"]
    assert [c["url"] for c in calls] == [
        "/backend-api/conversation/abc-123",
        "/backend-api/conversation/abc-123?rendering_mode=messages",
    ]
    assert all(c["auth"] == "Bearer tok-123" for c in calls)


def test_chatgpt_falls_back_to_the_page_and_says_partial(results):
    run = results["gpt_all_fail_dom_fallback"]
    assert run["source"] == "Visible page DOM (partial)" and run["partial"] is True
    assert len(run["confirms"]) == 1  # the user is asked before a partial export is saved
    assert "from the page" in run["markdown"] and "visible reply" in run["markdown"]
    assert len(run["calls"]) == 4  # token lookup, then all three endpoints


def test_chatgpt_pages_without_a_conversation_make_no_requests(results):
    run = results["gpt_home_page"]
    assert run["result"]["reason"] == "empty" and run["calls"] == []


def test_chatgpt_orders_by_time_when_there_is_no_current_node(results):
    assert _lines(results["gpt_no_current_node"]["markdown"])[-4:] == ["**You:**", "first", "**ChatGPT:**", "second"]


def test_a_page_nested_too_deep_for_the_converter_is_still_captured(results):
    deep = results["deep"]
    assert deep["result"]["ok"] and deep["result"]["turns"] == 2
    assert "bottom of the pile" in deep["markdown"]  # fell back to plain text instead of failing


def test_converter_keeps_code_literal(results):
    md = results["md"]
    assert md["inline_code_backslash"] == "Use `\\d+` on `C:\\Users`"  # no doubled backslashes inside code
    assert md["inline_code_backtick"] == "Type `` a`b `` now"
    assert md["fence_in_code"] == "````\n```py\nprint(1)\n```\n````"  # a longer fence than the one inside
    assert md["lang_cpp"] == "```c++\nint x;\n```"


def test_converter_keeps_the_spaces_and_lines_of_the_text(results):
    md = results["md"]
    assert md["emphasis_space"] == "a **bold** b"
    assert md["empty_bold"] == "xy"  # no empty ****
    assert md["div_lines"] == "Line one\n\nLine two"  # block lines stay apart
    assert md["div_spans"] == "ab"  # inline pieces stay together
    assert md["strike"] == "old ~~gone~~"


def test_converter_lists_links_images_and_tables(results):
    md = results["md"]
    assert md["ol_start"] == "3. three\n4. four"
    assert md["nested_ol"] == "1. one\n   - sub\n2. two"
    assert md["data_image"] == "[Image: pic]"  # never paste an embedded image into the file
    assert md["web_image"] == "![pic](https://x.example/a.png)"
    assert md["link_no_href"] == "just text" and md["link"] == "[site](https://x.example/p?a=1)"
    assert md["table_br"] == "| A | B |\n| --- | --- |\n| x y | p\\|q |\n| short |  |"
    assert md["structure"] == "## Title\n\n> quoted\n\n- a\n- b\n\n---"


def test_lookalike_hosts_do_not_get_a_real_sites_reader(results):
    d = results["detect"]
    assert d["claude.ai"] == ["claude", "adapter"] and d["CLAUDE.AI"] == ["claude", "adapter"]
    assert d["chat.claude.ai"] == ["claude", "adapter"]  # a real subdomain
    for fake in ("claude.ai.evil.com", "evilclaude.ai", "chat.openai.com.evil.io"):
        assert d[fake][1] == "unknown", fake
    assert d["www.perplexity.ai"] == ["perplexity-ai", "generic"]
    assert d[""] == ["web-chat", "unknown"]


def test_action_bars_and_relative_times_are_not_message_text(results):
    # seen on the real Claude page: "49 minutes ago" ended up in the assistant turn
    assert results["claude_actions_bar"]["turns"] == [["user", "Q"], ["assistant", "Answer"]]


def test_generic_reader_finds_roles_from_hints(results):
    for key in ("container", "wrappers", "custom_tags"):
        assert results[key]["strategy"] == "generic:attributes", key
        assert _roles(results[key]) == ["user", "assistant"], key
    assert results["articles"]["strategy"] == "generic:articles"
    assert _roles(results["articles"]) == ["unknown", "unknown"]


def test_generic_reader_is_not_fooled_by_layout_words(results):
    assert results["tailwind_me"]["turns"] == []  # "me-4" is a margin class, not a user
    assert results["widgets_only"]["turns"] == []  # <user-menu> / <model-selector> are not turns
    assert results["widgets_ignored"]["turns"] == [["user", "q"], ["assistant", "a"]]
    assert results["nothing"]["turns"] == []


def test_no_text_is_dropped_around_code_or_sections(results):
    assistant = dict(results["prose_around_code"]["turns"])["assistant"]
    assert "Intro." in assistant and "code()" in assistant and "Outro." in assistant
    assert dict(results["two_markdown_blocks"]["turns"])["assistant"] == "One\n\nTwo"


def test_capture_flow_delivers_to_hive(results):
    flow = results["flow_delivered"]
    assert flow["result"]["delivered"] == "hive" and flow["result"]["turns"] == 2
    assert flow["site"] == "claude" and flow["turnCount"] == 2
    assert "**You:**" in flow["markdown"] and "**Claude:**" in flow["markdown"]
    assert flow["downloads"] == [] and flow["alerts"] == []


def test_a_reloaded_extension_gets_plain_advice_and_loses_nothing(results):
    for key in ("flow_stale_throw", "flow_stale_lasterror"):
        flow = results[key]
        assert flow["result"]["delivered"] == "file"
        assert flow["result"]["why"] == "the extension was reloaded; refresh this tab to reconnect it"
        assert flow["downloads"] == ["Claude conversation_abc-123.md"]
        assert "Hi there" in flow["markdown"]


def test_capture_flow_falls_back_to_a_download_and_loses_nothing(results):
    flow = results["flow_fallback"]
    assert flow["result"]["delivered"] == "file"
    assert "not running" in flow["result"]["why"]
    assert flow["downloads"] == ["Claude conversation_abc-123.md"]
    assert "Hi there" in flow["markdown"] and "Hello" in flow["markdown"]


def test_the_button_comes_back_on_single_page_apps(results):
    assert results["button_survival"] == {"start": 1, "after_removal": 1, "after_body_swap": 1, "after_second_removal": 1}


def test_capture_titles_lose_the_site_name_and_nothing_else(results):
    assert results["titles"] == {
        "gemini": "Capture Test Acknowledgment",
        "claude": "Lorem ipsum test message",
        "bare_name": "Claude conversation",
        "site_word_in_title": "My notes",
        "prefix": "Budget plan",
        "dashes": "Python - a primer",
        "unknown_site": "My plan",
    }


def test_background_sends_with_the_pairing_and_explains_failures(results):
    ok = results["bg_ok"]
    assert ok["reply"] == {"ok": True, "saved": "a/b.md", "project": "p"}
    assert ok["calls"][0]["url"] == "http://127.0.0.1:47615/capture"
    assert ok["calls"][0]["auth"] == "Bearer t" and ok["calls"][0]["method"] == "POST"
    assert "not installed by Hive" in results["bg_unpaired"]["reply"]["reason"]
    assert results["bg_unpaired"]["calls"] == []  # nothing is sent without a pairing
    assert "no port or token" in results["bg_no_token"]["reply"]["reason"]
    assert "not running" in results["bg_down"]["reply"]["reason"]
    assert results["bg_bad_token"]["reply"] == {"ok": False, "reason": "Bad token. Reinstall the extension from Hive Planner."}


def test_popup_reports_each_outcome(results):
    assert results["popup_delivered"]["text"] == "Sent to Hive Planner (4 messages)."
    assert results["popup_delivered"]["kind"] == "status ok"
    fallback = results["popup_fallback_partial"]["text"]
    assert "Could not send to Hive Planner: Hive Planner is not running" in fallback and "t.md" in fallback
    assert "Older messages may be missing." in fallback
    assert "normal web page" in results["popup_internal_page"]["text"]
    assert results["popup_empty"]["text"] == "Nothing exported."
    assert "boom" in results["popup_failure"]["text"]


def test_download_only_saves_a_file_and_sends_nothing(results):
    flow = results["flow_download"]
    assert flow["sends"] == 0  # Hive is not contacted
    assert flow["result"]["delivered"] == "file" and "why" not in flow["result"]
    assert flow["downloads"] == ["Claude conversation_abc-123.md"] and flow["alerts"] == []


def test_popup_download_button_asks_for_a_file_and_names_it(results):
    got = results["popup_download"]
    assert got["asked"] == ["file"]
    assert got["text"] == "Downloaded t.md (2 messages) to your downloads."
    assert got["downloadDisabledAfter"] is False


def test_popup_says_which_project_and_file_a_sent_chat_went_to(results):
    got = results["popup_saved"]
    assert got["asked"] == ["hive"]
    assert got["text"].endswith('Saved in project "My Game": context-library/sources/chats/chatgpt/a.md')


def test_the_last_project_is_preselected_else_the_active_one(results):
    assert results["list_last"]["reply"]["selected"] == "B"
    assert results["list_stale_last"]["reply"]["selected"] == "A"  # the remembered one is no longer linked
    assert results["list_old_hive"]["reply"] == {"ok": False, "old": True}


def test_the_page_tab_asks_which_project_and_sends_the_choice(results):
    got = results["prompt_save"]
    assert got["asked"] and got["mode"] == "closed"  # the website cannot read the project names
    assert got["options"] == ["alpha  (active)", "beta"]
    assert got["sends"] == 1 and got["project"] == "B" and got["gone"]


def test_cancelling_the_prompt_sends_nothing(results):
    got = results["prompt_cancel"]
    assert got["sends"] == 0 and got["gone"] and got["label"] == "Send to Hive"


def test_a_redrawn_page_does_not_leave_capture_stuck(results):
    got = results["prompt_redraw"]
    assert got["survived"]  # a swapped <body> leaves the prompt in place
    assert got["sends"] == 0 and got["label"] == "Send to Hive"  # removed counts as Cancel


def test_one_project_needs_no_question(results):
    got = results["prompt_one"]
    assert not got["asked"] and got["sends"] == 1 and got["project"] is None


def test_the_popup_drop_down_decides_where_the_chat_goes(results):
    got = results["popup_projects"]
    assert got["rowShown"] and got["chosen"] == ["B"]


def test_an_early_click_waits_for_the_project_list(results):
    assert results["popup_early_click"]["chosen"] == ["B"]


def test_an_older_hive_shows_no_drop_down_and_says_why(results):
    got = results["popup_old_hive"]
    assert not got["rowShown"] and got["noteShown"] and got["chosen"] == [""]


def test_popup_shows_which_version_is_loaded(results):
    assert results["popup_delivered"]["version"] == "Hive Chat Capture v9.9.9"


def test_popup_injects_the_scripts_when_the_page_has_none(results):
    ok = results["popup_injects_then_works"]
    assert ok["injected"] == 5 and ok["text"].startswith("Sent to Hive Planner")
    assert results["popup_never_starts"]["text"] == "Refresh the chat tab, then try again."
    assert "Cannot access" in results["popup_cannot_inject"]["text"]
    for key in ("popup_delivered", "popup_failure", "popup_never_starts", "popup_cannot_inject"):
        assert results[key]["disabledAfter"] is False  # the button always comes back


def test_history_scroll_puts_a_bottom_reader_back(results):
    assert results["scroll_at_bottom"] == 800
    assert results["scroll_mid_page"] == 0
