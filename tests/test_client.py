import pytest
from unittest.mock import MagicMock, patch
from datetime import datetime, timezone

from leetcode_tracker.client import LeetCodeClient
from leetcode_tracker.models import LeetCodeStats


def test_get_username():
    """Test get_username method with various formats."""
    # Standard URL
    assert LeetCodeClient.get_username("https://leetcode.com/u/HarshitDixit78/") == "HarshitDixit78"
    assert LeetCodeClient.get_username("https://leetcode.com/Aryan_05_") == "Aryan_05_"
    
    # Case variations and missing scheme
    assert LeetCodeClient.get_username("Leetcode.com/u/sawin_kumar") == "sawin_kumar"
    assert LeetCodeClient.get_username("LEETCODE.COM/u/sawin_kumar/") == "sawin_kumar"
    assert LeetCodeClient.get_username("http://LeetCode.com/sawin_kumar") == "sawin_kumar"
    
    # Profile format (including with trailing URLs)
    assert LeetCodeClient.get_username("Aniruddha_0007 - LeetCode Profile") == "Aniruddha_0007"
    assert LeetCodeClient.get_username("BrainStack - LeetCode Profile https://share.google/123") == "BrainStack"
    
    # Plain username
    assert LeetCodeClient.get_username("just_a_username") == "just_a_username"
    
    # Non-strings, blacklisted placeholders, and invalid patterns
    assert LeetCodeClient.get_username(None) is None
    assert LeetCodeClient.get_username(123) is None
    assert LeetCodeClient.get_username("nil") is None
    assert LeetCodeClient.get_username("NIL") is None
    assert LeetCodeClient.get_username("null") is None
    assert LeetCodeClient.get_username("n/a") is None
    assert LeetCodeClient.get_username("-") is None
    assert LeetCodeClient.get_username("https://leetcode.com/problemset/") is None
    assert LeetCodeClient.get_username("invalid url with spaces") is None
    assert LeetCodeClient.get_username("slash/in/name") is None


@patch("leetcode_tracker.client.session.post")
def test_fetch_private_profile_counts_success(mock_post):
    """Test fetch_private_profile_counts on successful API call."""
    mock_post.return_value = MagicMock(
        status_code=200,
        json=lambda: {
            "data": {
                "matchedUser": {
                    "submitStats": {
                        "acSubmissionNum": [
                            {"difficulty": "All", "count": 100},
                            {"difficulty": "Easy", "count": 50},
                            {"difficulty": "Medium", "count": 30},
                            {"difficulty": "Hard", "count": 20},
                        ]
                    }
                }
            }
        }
    )
    
    client = LeetCodeClient()
    username, counts = client.fetch_private_profile_counts("test_private")
    assert username == "test_private"
    assert counts == {"All": 100, "Easy": 50, "Medium": 30, "Hard": 20}
    mock_post.assert_called_once()


@patch("leetcode_tracker.client.session.post")
def test_fetch_private_profile_counts_retry_success(mock_post):
    """Test fetch_private_profile_counts where first request fails and second succeeds."""
    mock_err = MagicMock(status_code=500)
    mock_ok = MagicMock(
        status_code=200,
        json=lambda: {
            "data": {
                "matchedUser": {
                    "submitStats": {
                        "acSubmissionNum": [
                            {"difficulty": "All", "count": 10}
                        ]
                    }
                }
            }
        }
    )
    # Return error on 1st call, ok on 2nd call
    mock_post.side_effect = [Exception("Timeout"), mock_ok]
    
    with patch("time.sleep") as mock_sleep:
        client = LeetCodeClient()
        username, counts = client.fetch_private_profile_counts("test_private")
        assert username == "test_private"
        assert counts == {"All": 10}
        assert mock_post.call_count == 2
        mock_sleep.assert_called_once_with(1)


@patch("leetcode_tracker.client.session.post")
def test_fetch_private_profile_counts_failure(mock_post):
    """Test fetch_private_profile_counts fallback when all attempts fail."""
    mock_post.side_effect = Exception("API offline")
    
    with patch("time.sleep"):
        client = LeetCodeClient()
        username, counts = client.fetch_private_profile_counts("test_failed")
        assert username == "test_failed"
        assert counts is None
        assert mock_post.call_count == 2


@patch("leetcode_tracker.client.session.post")
def test_fetch_private_profile_counts_null_matched_user(mock_post):
    """A 200 response with matchedUser null is a failure, not zero solves."""
    mock_post.return_value = MagicMock(
        status_code=200, json=lambda: {"data": {"matchedUser": None}}
    )
    username, counts = LeetCodeClient().fetch_private_profile_counts("ghost")
    assert username == "ghost"
    assert counts is None


@patch("leetcode_tracker.client.session.post")
def test_fetch_stats_batch_private_fetch_failure_is_failed(mock_post):
    """If the private-profile fallback fails, stats are FAILED with no counts (never zeros)."""
    mock_post.return_value = MagicMock(
        status_code=200,
        json=lambda: {
            "data": {"user0": None},
            "errors": [{"path": ["user0"], "message": "No permission to view calendar"}],
        },
    )
    client = LeetCodeClient()
    with patch.object(client, "fetch_private_profile_counts") as mock_private:
        mock_private.return_value = ("private_user", None)
        results = client.fetch_stats_batch(["private_user"])

    assert results["private_user"].error == "FAILED"
    assert results["private_user"].counts is None


@patch("leetcode_tracker.client.session.post")
def test_fetch_solved_since_start(mock_post):
    """Test fetch_solved_since_start logic counting unique slug submissions after threshold."""
    mock_post.return_value = MagicMock(
        status_code=200,
        json=lambda: {
            "data": {
                "recentAcSubmissionList": [
                    {"titleSlug": "two-sum", "timestamp": "1005"},
                    {"titleSlug": "three-sum", "timestamp": "1004"},
                    {"titleSlug": "two-sum", "timestamp": "1003"},  # duplicate slug
                    {"titleSlug": "four-sum", "timestamp": "999"},   # before start_ts
                ]
            }
        }
    )
    
    client = LeetCodeClient()
    # start_ts = 1000
    count = client.fetch_solved_since_start("test_user", start_ts=1000)
    # unique sum should be 'two-sum' and 'three-sum' (count = 2)
    assert count == 2


@patch("leetcode_tracker.client.session.post")
def test_fetch_solved_since_start_empty(mock_post):
    """Test fetch_solved_since_start returning 0 on empty submissions."""
    mock_post.return_value = MagicMock(
        status_code=200,
        json=lambda: {"data": {"recentAcSubmissionList": []}}
    )
    client = LeetCodeClient()
    assert client.fetch_solved_since_start("test_user") == 0


@patch("leetcode_tracker.client.session.post")
def test_fetch_daily_unique_solved(mock_post):
    """Test fetch_daily_unique_solved filters submissions correctly by timestamp and counts unique slugs."""
    mock_post.return_value = MagicMock(
        status_code=200,
        json=lambda: {
            "data": {
                "recentAcSubmissionList": [
                    {"titleSlug": "two-sum", "timestamp": "1500"},      # In range
                    {"titleSlug": "two-sum", "timestamp": "1600"},      # In range, duplicate slug
                    {"titleSlug": "three-sum", "timestamp": "1700"},    # In range
                    {"titleSlug": "four-sum", "timestamp": "900"},      # Before range
                    {"titleSlug": "five-sum", "timestamp": "2000"},     # After range
                ]
            }
        }
    )
    client = LeetCodeClient()
    # start_ts = 1000, end_ts = 1800
    count = client.fetch_daily_unique_solved("test_user", start_ts=1000, end_ts=1800)
    # unique sum should be 'two-sum' and 'three-sum' (count = 2)
    assert count == 2


@patch("leetcode_tracker.client.session.post")
def test_fetch_stats_batch_empty_and_blacklist(mock_post):
    """Test fetch_stats_batch behavior with empty input or blacklisted usernames."""
    client = LeetCodeClient()
    
    # Empty usernames
    assert client.fetch_stats_batch([]) == {}
    
    # Blacklisted and placeholder invalid usernames only
    res = client.fetch_stats_batch(["problemset", "contest", "__INVALID_ID_10__"])
    assert len(res) == 3
    assert res["problemset"].error == "INVALID"
    assert res["contest"].error == "INVALID"
    assert res["__INVALID_ID_10__"].error == "INVALID"
    mock_post.assert_not_called()


@patch("leetcode_tracker.client.session.post")
def test_fetch_stats_batch_success(mock_post):
    """Test fetch_stats_batch returns stats correctly for valid public usernames."""
    mock_post.return_value = MagicMock(
        status_code=200,
        json=lambda: {
            "data": {
                "user0": {
                    "submitStats": {
                        "acSubmissionNum": [
                            {"difficulty": "All", "count": 20},
                            {"difficulty": "Easy", "count": 15},
                            {"difficulty": "Medium", "count": 5},
                            {"difficulty": "Hard", "count": 0},
                        ]
                    },
                    "userCalendar": {
                        "submissionCalendar": '{"1780858000": 1}'
                    }
                }
            }
        }
    )
    
    client = LeetCodeClient()
    results = client.fetch_stats_batch(["valid_student"])
    
    assert "valid_student" in results
    stats = results["valid_student"]
    assert stats.error is None
    assert stats.counts == {"All": 20, "Easy": 15, "Medium": 5, "Hard": 0}
    assert stats.last_submission == datetime.fromtimestamp(1780858000, tz=timezone.utc)


@patch("leetcode_tracker.client.session.post")
def test_fetch_stats_batch_errors(mock_post):
    """Test fetch_stats_batch identifies INVALID and PRIVATE profiles via error payload."""
    mock_post.return_value = MagicMock(
        status_code=200,
        json=lambda: {
            "data": {
                "user0": None,
                "user1": None,
            },
            "errors": [
                {
                    "path": ["user0"],
                    "message": "User does not exist"
                },
                {
                    "path": ["user1"],
                    "message": "No permission to view calendar"
                }
            ]
        }
    )
    
    # Mock fallback for the private user:
    # user1 gets flagged as PRIVATE, which triggers fetch_private_profile_counts
    # We will patch fetch_private_profile_counts to return simple counts
    client = LeetCodeClient()
    with patch.object(client, "fetch_private_profile_counts") as mock_private:
        mock_private.return_value = ("private_user", {"All": 5})
        
        results = client.fetch_stats_batch(["invalid_user", "private_user"])
        
        assert results["invalid_user"].error == "INVALID"
        assert results["private_user"].error == "PRIVATE_INACTIVE"
        assert results["private_user"].counts == {"All": 5}
        mock_private.assert_called_once_with("private_user")


@patch("leetcode_tracker.client.session.post")
def test_fetch_stats_batch_http_failure_fallback(mock_post):
    """Test fetch_stats_batch falls back to individual fetching when batch response fails."""
    # First batch post returns 500
    mock_fail = MagicMock(status_code=500)
    # Subsequent calls (individual fallback calls) return 200
    mock_ok = MagicMock(
        status_code=200,
        json=lambda: {
            "data": {
                "user0": {
                    "submitStats": {"acSubmissionNum": [{"difficulty": "All", "count": 10}]},
                    "userCalendar": {"submissionCalendar": "{}"}
                }
            }
        }
    )
    mock_post.side_effect = [mock_fail, mock_fail, mock_fail, mock_ok, mock_ok]
    
    client = LeetCodeClient()
    with patch("time.sleep"):
        # Batch of 2 users
        results = client.fetch_stats_batch(["u1", "u2"])
        
        assert results["u1"].counts == {"All": 10}
        assert results["u2"].counts == {"All": 10}
        # Call count: 3 batch retries + 2 individual runs = 5
        assert mock_post.call_count == 5
