"""Last look 23 Dec 2026: today's host answers an unknown route with 404 and {"error": "not_found"}."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import host_api  # noqa: E402


def test_todays_not_found_counts_as_an_older_host():
    assert host_api._route_unknown({}) is True
    assert host_api._route_unknown({"error": "not_found"}) is True
    assert host_api._route_unknown({"ok": False, "error": "Not found"}) is True


def test_a_404_that_says_more_is_a_real_answer():
    assert host_api._route_unknown({"error": "No launcher account"}) is False
    assert host_api._route_unknown({"error": "not_found", "steamId": "76561190000000001"}) is False
