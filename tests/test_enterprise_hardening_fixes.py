"""Regression coverage for the enterprise-hardening fixes.

Covers three production-safety fixes:
1. In-memory rate-limit / idempotency fallback caches are swept so they
   cannot grow without bound when Redis is not configured.
2. ``clear_idempotent_cache`` uses SCAN instead of the blocking KEYS command.
3. ``@Scheduled(distributed=True)`` only runs on one instance per fire via a
   Redis lock, and degrades to local execution when Redis is absent.
"""
import asyncio

import pytest

from springbootai.annotations.core import RateLimit, Scheduled
from springbootai.aop import comprehensive_aop as aop
from springbootai.scheduling.scheduler import Scheduler


# --------------------------------------------------------------------------
# Fix 1: bounded in-memory fallback caches
# --------------------------------------------------------------------------
def test_rate_limit_local_fallback_records_expiry_and_is_swept(monkeypatch):
    monkeypatch.setattr(aop.redis_client, "get_client", lambda: None)
    # The redis_client is a process-wide singleton; isolate from any leaked
    # "distributed required" flag so the local fallback path is exercised.
    monkeypatch.setattr(aop.redis_client, "_distributed_required", False, raising=False)
    aop._rate_limit_local_cache.clear()
    aop._rate_limit_expiry.clear()

    @aop.rate_limit_decorator(RateLimit(max_requests=5, time_window=1))
    def business():
        return "ok"

    business()

    # The fallback path recorded both the window entries and a per-key expiry.
    assert aop._rate_limit_local_cache
    assert aop._rate_limit_expiry
    key = next(iter(aop._rate_limit_expiry))

    # Once the window elapses, a forced sweep drops the stale key entirely so
    # one-shot keys (per-user / per-IP / per-request) cannot accumulate.
    aop._sweep_local_guard_caches(aop._rate_limit_expiry[key] + 1, force=True)
    assert key not in aop._rate_limit_local_cache
    assert key not in aop._rate_limit_expiry


def test_sweep_preserves_in_progress_idempotency_placeholder():
    aop._idempotent_local_cache.clear()
    aop._idempotent_expire_times.clear()

    aop._idempotent_local_cache["done"] = "value"
    aop._idempotent_expire_times["done"] = 100.0
    aop._idempotent_local_cache["running"] = aop._IDEMPOTENT_PROCESSING
    aop._idempotent_expire_times["running"] = 100.0

    aop._sweep_local_guard_caches(1000.0, force=True)

    # Expired finished entry is reclaimed...
    assert "done" not in aop._idempotent_local_cache
    assert "done" not in aop._idempotent_expire_times
    # ...but an in-progress placeholder must survive, otherwise a concurrent
    # duplicate operation would be wrongly allowed through.
    assert aop._idempotent_local_cache["running"] is aop._IDEMPOTENT_PROCESSING


def test_sweep_is_throttled_without_force():
    aop._rate_limit_local_cache.clear()
    aop._rate_limit_expiry.clear()
    aop._rate_limit_local_cache["k"] = [0.0]
    aop._rate_limit_expiry["k"] = 1.0
    aop._local_cache_last_sweep = 10_000.0

    # now close to last_sweep -> throttled, nothing removed even though expired.
    aop._sweep_local_guard_caches(10_001.0, force=False)
    assert "k" in aop._rate_limit_local_cache

    # forcing bypasses the throttle.
    aop._sweep_local_guard_caches(10_001.0, force=True)
    assert "k" not in aop._rate_limit_local_cache


# --------------------------------------------------------------------------
# Fix 2: SCAN instead of KEYS
# --------------------------------------------------------------------------
def test_clear_idempotent_cache_uses_scan_not_keys(monkeypatch):
    class FakeRedis:
        def __init__(self):
            self.deleted = []

        def keys(self, *_args, **_kwargs):  # pragma: no cover - must not run
            raise AssertionError("KEYS blocks Redis; clear must use SCAN")

        def scan_iter(self, match=None, count=None):
            assert match == "idempotent:*"
            yield from ["idempotent:a", "idempotent:b"]

        def delete(self, *keys):
            self.deleted.extend(keys)
            return len(keys)

    fake = FakeRedis()
    monkeypatch.setattr(aop.redis_client, "get_client", lambda: fake)
    aop._idempotent_local_cache["x"] = "y"
    aop._idempotent_expire_times["x"] = 1.0

    aop.clear_idempotent_cache()

    assert set(fake.deleted) == {"idempotent:a", "idempotent:b"}
    assert not aop._idempotent_local_cache
    assert not aop._idempotent_expire_times


# --------------------------------------------------------------------------
# Fix 3: distributed scheduler lock
# --------------------------------------------------------------------------
def _patch_scheduler_redis(monkeypatch, client):
    import springbootai.utils.redis_client as rc_module
    monkeypatch.setattr(rc_module.redis_client, "get_client", lambda: client)


def test_cluster_lock_runs_locally_when_redis_absent(monkeypatch):
    _patch_scheduler_redis(monkeypatch, None)
    sched = Scheduler()
    # No coordination infra -> single-instance assumption, must still run.
    assert sched._try_acquire_cluster_lock("job", 10.0) is True


def test_cluster_lock_sets_nx_ex_and_acquires(monkeypatch):
    captured = {}

    class FakeRedis:
        def set(self, key, value, nx=None, ex=None):
            captured.update(key=key, value=value, nx=nx, ex=ex)
            return True

    _patch_scheduler_redis(monkeypatch, FakeRedis())
    sched = Scheduler()

    assert sched._try_acquire_cluster_lock("job", 9.0) is True
    assert captured["key"] == "scheduler:lock:job"
    assert captured["nx"] is True
    assert captured["ex"] == 9  # ceil(9.0)
    assert captured["value"]  # a non-empty owner token


def test_cluster_lock_skips_when_held_by_other_instance(monkeypatch):
    class FakeRedis:
        def set(self, *_args, **_kwargs):
            return None  # NX failed -> another instance holds it

    _patch_scheduler_redis(monkeypatch, FakeRedis())
    sched = Scheduler()
    assert sched._try_acquire_cluster_lock("job", 10.0) is False


def test_cluster_lock_skips_on_redis_error(monkeypatch):
    class FakeRedis:
        def set(self, *_args, **_kwargs):
            raise RuntimeError("redis down")

    _patch_scheduler_redis(monkeypatch, FakeRedis())
    sched = Scheduler()
    # Redis configured but unavailable -> skip this fire rather than risk a
    # duplicate run across the cluster.
    assert sched._try_acquire_cluster_lock("job", 10.0) is False


def test_invoke_guarded_skips_when_lock_not_acquired(monkeypatch):
    sched = Scheduler()
    monkeypatch.setattr(sched, "_try_acquire_cluster_lock", lambda *a, **k: False)
    calls = []
    asyncio.run(sched._invoke_guarded("t", lambda: calls.append(1), "lock", 10.0))
    assert calls == []


def test_invoke_guarded_runs_when_lock_acquired(monkeypatch):
    sched = Scheduler()
    monkeypatch.setattr(sched, "_try_acquire_cluster_lock", lambda *a, **k: True)
    calls = []
    asyncio.run(sched._invoke_guarded("t", lambda: calls.append(1), "lock", 10.0))
    assert calls == [1]


def test_invoke_guarded_runs_without_lock_key():
    sched = Scheduler()
    calls = []
    asyncio.run(sched._invoke_guarded("t", lambda: calls.append(1), None, 0.0))
    assert calls == [1]


def test_scheduled_annotation_exposes_distributed_fields():
    ann = Scheduled(fixed_rate=1000, distributed=True, lock_name="mylock", lock_ttl=5.0)
    assert ann.distributed is True
    assert ann.lock_name == "mylock"
    assert ann.lock_ttl == 5.0


def test_scheduled_annotation_defaults_to_non_distributed():
    ann = Scheduled(cron="0 0 * * *")
    assert ann.distributed is False
    assert ann.lock_name is None
    assert ann.lock_ttl is None


def test_scheduled_annotation_rejects_non_positive_lock_ttl():
    with pytest.raises(ValueError):
        Scheduled(fixed_rate=1000, distributed=True, lock_ttl=0)
