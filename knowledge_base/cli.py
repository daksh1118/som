"""``som-kb`` command-line tool for KB bundle authoring and release management.

Commands:
    validate <dir>                 validate a bundle and print its checksum + row counts
    schema [--write|--check]       print, write or drift-check the generated JSON Schema
    import <dir> --user ID         import a bundle as a draft release (DB)
    activate <release-id> --user   activate a draft (pharmacist; golden suite gate is mandatory)
    retire <release-id> --user     retire a draft or active release
    list                           list releases (DB)

The DB commands take identity from ``--user`` and ``--roles`` here for operator use.
The API (Phase 3+) takes identity from the verified OIDC token instead.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import uuid
from pathlib import Path

from knowledge_base.loader import load_bundle_from_directory
from knowledge_base.repository import KBReleaseRepository, activate_recording_failures
from knowledge_base.schemas import BUNDLE_SCHEMA_PATH, render_bundle_schema
from services.common.auth import Principal, Role
from services.common.config import get_settings
from services.common.db import create_engine, session_factory, transaction
from services.common.errors import DomainError


def _principal(args: argparse.Namespace) -> Principal:
    return Principal(
        user_id=args.user,
        tenant_id="kb-admin",
        roles=frozenset(Role(r) for r in args.roles.split(",") if r),
    )


def _cmd_validate(args: argparse.Namespace) -> int:
    bundle = load_bundle_from_directory(Path(args.path))
    counts = {t: len(getattr(bundle.content, t)) for t in type(bundle.content).model_fields}
    print(json.dumps(  # noqa: T201 (CLI output)
        {"version": bundle.manifest.version, "label": bundle.manifest.label,
         "synthetic": bundle.manifest.synthetic, "checksum": bundle.checksum, "rows": counts},
        indent=2, ensure_ascii=False,
    ))
    return 0


def _cmd_schema(args: argparse.Namespace) -> int:
    from knowledge_base.criteria import CRITERIA_SCHEMA_PATH, render_logic_schema  # noqa: PLC0415
    from services.rule_engine.policy import POLICY_SCHEMA_PATH, render_policy_schema  # noqa: PLC0415

    schemas = (
        (BUNDLE_SCHEMA_PATH, render_bundle_schema()),
        (POLICY_SCHEMA_PATH, render_policy_schema()),
        (CRITERIA_SCHEMA_PATH, render_logic_schema()),
    )
    if args.write:
        for path, rendered in schemas:
            path.write_text(rendered, encoding="utf-8")
        return 0
    if args.check:
        stale = [p.name for p, r in schemas if (p.read_text(encoding="utf-8") if p.exists() else "") != r]
        if stale:
            print(f"{', '.join(stale)} out of date; run: som-kb schema --write", file=sys.stderr)  # noqa: T201
            return 1
        return 0
    sys.stdout.write(schemas[0][1])
    return 0


async def _db_command(args: argparse.Namespace) -> int:
    settings = get_settings()
    engine = create_engine(settings.database)
    factory = session_factory(engine)
    repo = KBReleaseRepository(allow_synthetic=settings.kb.allow_synthetic)
    try:
        if args.command == "activate":
            # The golden clinical suite is a mandatory activation gate (no flag disables it).
            from services.rule_engine.golden import GoldenSuiteGate  # noqa: PLC0415 (heavy import)
            from services.rule_engine.policy import load_policy  # noqa: PLC0415

            gate = GoldenSuiteGate(settings.kb.golden_suite_dir, load_policy(), settings.kb.golden_min_cases_per_check)
            results = await activate_recording_failures(
                repo, factory, uuid.UUID(args.release_id), _principal(args), gates=[gate]
            )
            print(json.dumps({"activated": args.release_id,  # noqa: T201
                              "gates": [{"gate": r.gate, "detail": r.detail} for r in results]}))
            return 0
        async with transaction(factory) as session:
            if args.command == "import":
                bundle = load_bundle_from_directory(Path(args.path))
                rid = await repo.import_bundle(session, bundle, _principal(args))
                print(json.dumps({"release_id": str(rid), "status": "draft", "checksum": bundle.checksum}))  # noqa: T201
            elif args.command == "retire":
                await repo.retire(session, uuid.UUID(args.release_id), _principal(args))
                print(json.dumps({"retired": args.release_id}))  # noqa: T201
            elif args.command == "list":
                for r in await repo.list_releases(session):
                    print(f"{r.id}  {r.version:<16} {r.status.value:<8} synthetic={r.synthetic}  {r.checksum[:12]}")  # noqa: T201
    finally:
        await engine.dispose()
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Argument parser for ``som-kb``."""
    parser = argparse.ArgumentParser(prog="som-kb", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("validate")
    p.add_argument("path")
    p = sub.add_parser("schema")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--write", action="store_true")
    g.add_argument("--check", action="store_true")

    for name in ("import", "activate", "retire"):
        p = sub.add_parser(name)
        p.add_argument("path" if name == "import" else "release_id")
        p.add_argument("--user", required=True)
        p.add_argument("--roles", default="pharmacist" if name == "activate" else "admin")
    sub.add_parser("list")
    return parser


def main(argv: list[str] | None = None) -> int:
    """Entry point."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8")
    args = build_parser().parse_args(argv)
    try:
        if args.command == "validate":
            return _cmd_validate(args)
        if args.command == "schema":
            return _cmd_schema(args)
        return asyncio.run(_db_command(args))
    except DomainError as exc:
        print(json.dumps(exc.to_problem().model_dump(exclude_none=True), indent=2), file=sys.stderr)  # noqa: T201
        return 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
