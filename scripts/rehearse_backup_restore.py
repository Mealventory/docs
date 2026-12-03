#!/usr/bin/env python3
"""Offline-only PostgreSQL + photo backup/restore rehearsal.

Starts TWO disposable PostgreSQL 16 containers with no network, no ports and
no host volume mounts. Uses only synthetic accounts, photos and database rows.
Never reads DATABASE_URL, Supabase secrets, or a live project's credentials.
"""
from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import time
from datetime import datetime, timezone
from uuid import uuid4
import zlib

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "scripts" / "recovery_fixture.sql"
DB = "recovery_fixture"
IMAGE_BUCKET = "pantry-item-images"
HOUSE_A = "11111111-1111-4111-8111-111111111111"
HOUSE_B = "22222222-2222-4222-8222-222222222222"
USER_A = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
USER_B = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
PHOTO_A = f"{HOUSE_A}/33333333-3333-4333-8333-333333333333/photo.png"
PHOTO_B = f"{HOUSE_B}/55555555-5555-4555-8555-555555555555/photo.png"


def run(*argv: str, data: bytes | None = None, output=None, timeout: int = 100):
    completed = subprocess.run(
        argv, input=data, stdout=output if output is not None else subprocess.PIPE,
        stderr=subprocess.PIPE, timeout=timeout, check=False,
    )
    if completed.returncode:
        # No credentials or production identifiers ever enter these commands.
        message = completed.stderr.decode(errors="replace").strip()
        raise RuntimeError(f"Rehearsal command failed ({argv[0]}): {message[:2500]}")
    return completed.stdout or b""


def ready(container: str):
    for _ in range(60):
        attempt = subprocess.run(
            ["docker", "exec", container, "pg_isready", "-U", "postgres", "-d", DB],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
        )
        if attempt.returncode == 0:
            return
        time.sleep(1)
    raise RuntimeError("Disposable PostgreSQL container did not become ready")


def query(container: str, sql: str) -> str:
    return run(
        "docker", "exec", container,
        "psql", "-X", "-q", "-A", "-t", "-v", "ON_ERROR_STOP=1",
        "-U", "postgres", "-d", DB, "-c", sql,
    ).decode().strip()


def assert_equal(actual, expected, label: str):
    if actual != expected:
        raise AssertionError(f"{label}: expected {expected!r}, got {actual!r}")


def one_pixel_png(rgb: tuple[int, int, int]) -> bytes:
    """Make deterministic, *valid* 1x1 PNG photos without image dependencies."""
    def chunk(name: bytes, body: bytes):
        payload = name + body
        return struct.pack(">I", len(body)) + payload + struct.pack(
            ">I", zlib.crc32(payload) & 0xFFFFFFFF
        )
    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    pixels = zlib.compress(bytes((0, *rgb)))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", pixels) + chunk(b"IEND", b"")


def create_photo_archive(path: Path) -> dict[str, str]:
    originals = {
        PHOTO_A: one_pixel_png((230, 25, 40)),
        PHOTO_B: one_pixel_png((25, 100, 225)),
    }
    with tarfile.open(path, mode="w:gz") as archive:
        for ref, content in originals.items():
            info = tarfile.TarInfo(name=f"{IMAGE_BUCKET}/{ref}")
            info.size = len(content)
            info.mode = 0o600
            archive.addfile(info, io.BytesIO(content))
    return {key: hashlib.sha256(value).hexdigest() for key, value in originals.items()}


def verify_photo_archive(path: Path, refs: list[str], original_hashes: dict[str, str]):
    assert_equal(sorted(refs), sorted(original_hashes), "photo database references")
    with tarfile.open(path, mode="r:gz") as archive:
        assert_equal(
            sorted(member.name for member in archive.getmembers()),
            sorted(f"{IMAGE_BUCKET}/{ref}" for ref in refs),
            "photo archive members",
        )
        for ref in refs:
            # Read exact, database-confirmed paths rather than extracting a tar
            # tree. This cannot follow symlinks or traverse the filesystem.
            member = archive.getmember(f"{IMAGE_BUCKET}/{ref}")
            if not member.isfile() or member.size > 5 * 1024 * 1024:
                raise AssertionError("Invalid archived photo metadata")
            source = archive.extractfile(member)
            if source is None:
                raise AssertionError("Photo could not be read")
            restored = source.read()
            assert_equal(hashlib.sha256(restored).hexdigest(), original_hashes[ref], ref)


def tenant_count(container: str, user: str, household: str | None = None) -> int:
    where = f" WHERE household_id = '{household}'" if household else ""
    # The unprivileged reader must get row filtering from the DB's RLS policy.
    sql = (
        "BEGIN; SET LOCAL ROLE recovery_reader; "
        f"SET LOCAL app.user_id = '{user}'; "
        f"SELECT count(*) FROM public.inventory_items{where}; ROLLBACK;"
    )
    return int(query(container, sql))


def rehearsal():
    if shutil.which("docker") is None:
        raise RuntimeError("Docker is required. No live database will be used.")
    suffix = uuid4().hex[:12]
    source = f"mealventory-source-{suffix}"
    target = f"mealventory-restore-{suffix}"
    created = []
    try:
        with tempfile.TemporaryDirectory(prefix="mealventory-recovery-") as folder:
            folder = Path(folder)
            dump = folder / "household.dump"
            photos = folder / "photos.tar.gz"

            for name in (source, target):
                run(
                    "docker", "run", "--detach", "--name", name,
                    "--network", "none", "--label", "mealventory.rehearsal=true",
                    "--env", "POSTGRES_HOST_AUTH_METHOD=trust",
                    "--env", f"POSTGRES_DB={DB}", "postgres:16",
                    timeout=150,
                )
                created.append(name)
                ready(name)
                # Roles are cluster-global and excluded from pg_dump. Provision
                # the test reader separately on BOTH source and target.
                query(name, "CREATE ROLE recovery_reader NOLOGIN")

            fixture = FIXTURE.read_bytes()
            run(
                "docker", "exec", "-i", source, "psql",
                "-X", "-v", "ON_ERROR_STOP=1",
                "-U", "postgres", "-d", DB, data=fixture,
            )
            assert_equal(query(source, "SELECT COUNT(*) FROM public.inventory_items"), "3", "seed inventory rows")

            hashes = create_photo_archive(photos)
            with dump.open("wb") as out:
                run(
                    "docker", "exec", source, "pg_dump",
                    "-Fc", "--no-owner", "--no-acl", "-U", "postgres", "-d", DB,
                    output=out,
                )
            backup_time = datetime.now(timezone.utc)

            # This item was written AFTER the backup: intentionally absent from
            # the recovery point, demonstrating snapshot data-loss limitations.
            query(source, (
                "INSERT INTO public.inventory_items VALUES "
                "('66666666-6666-4666-8666-666666666666',"
                f"'{HOUSE_A}','Post-backup change',NULL)"
            ))
            assert_equal(query(source, "SELECT COUNT(*) FROM public.inventory_items"), "4", "post-backup source rows")

            restore_begin = time.monotonic()
            with dump.open("rb") as inp:
                result = subprocess.run(
                    [
                        "docker", "exec", "-i", target, "pg_restore",
                        "--exit-on-error", "--no-owner", "--no-acl",
                        "-U", "postgres", "-d", DB,
                    ],
                    stdin=inp, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    timeout=100, check=False,
                )
                if result.returncode:
                    raise RuntimeError("Disposable pg_restore failed: " +
                                       result.stderr.decode(errors="replace")[:2500])

            # The archive deliberately excludes role grants (--no-acl).
            # Reprovision privileges in the replacement cluster before testing
            # policy-based access as the nonprivileged synthetic reader.
            query(target, "GRANT USAGE ON SCHEMA public TO recovery_reader")
            query(target, "GRANT SELECT ON public.household_members, public.inventory_items TO recovery_reader")

            assert_equal(query(target, "SELECT COUNT(*) FROM public.households"), "2", "household count")
            assert_equal(query(target, "SELECT COUNT(*) FROM public.household_members"), "2", "membership count")
            assert_equal(query(target, "SELECT COUNT(*) FROM public.inventory_items"), "3", "inventory count")
            assert_equal(query(target, "SELECT version_num FROM public.alembic_version"),
                         "synthetic_fixture_1", "schema revision marker")
            assert_equal(query(target, "SELECT COUNT(*) FROM public.inventory_items WHERE item_name='Post-backup change'"),
                         "0", "post-snapshot mutation excluded")

            assert_equal(tenant_count(target, USER_A), 2, "household A member visible items")
            assert_equal(tenant_count(target, USER_B), 1, "household B member visible items")
            assert_equal(tenant_count(target, USER_A, HOUSE_B), 0, "A cannot read B's items")
            assert_equal(tenant_count(target, USER_B, HOUSE_A), 0, "B cannot read A's items")

            pairs = query(target, (
                "SELECT household_id::text || '|' || image_ref "
                "FROM public.inventory_items WHERE image_ref IS NOT NULL ORDER BY image_ref"
            )).splitlines()
            refs = []
            for row in pairs:
                household, ref = row.split("|", 1)
                if not ref.startswith(household + "/"):
                    raise AssertionError("Restored photo path is outside the item's household")
                refs.append(ref)
            verify_photo_archive(photos, refs, hashes)
            duration = round(time.monotonic() - restore_begin, 3)
            snapshot_age = round(
                (datetime.now(timezone.utc) - backup_time).total_seconds(), 3
            )
            print(json.dumps({
                "result": "PASS",
                "scope": "synthetic disposable PostgreSQL + archived object bytes",
                "households_restored": 2,
                "memberships_restored": 2,
                "inventory_rows_restored": 3,
                "photo_objects_restored_with_matching_sha256": len(refs),
                "household_a_visible_items": 2,
                "household_b_visible_items": 1,
                "cross_household_rows_visible": 0,
                "post_backup_change_restored": False,
                "restore_elapsed_seconds": duration,
                "snapshot_age_at_verification_seconds": snapshot_age,
                "live_db_access": False,
                "live_supabase_storage_access": False,
            }, indent=2))
    finally:
        for name in reversed(created):
            subprocess.run(
                ["docker", "rm", "-f", name],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
            )


if __name__ == "__main__":
    try:
        rehearsal()
    except (RuntimeError, AssertionError, subprocess.TimeoutExpired) as exc:
        print(f"Backup rehearsal FAILED: {exc}", file=sys.stderr)
        raise SystemExit(1)
