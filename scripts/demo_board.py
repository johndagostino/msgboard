"""Fill a fresh database with a realistic demo board.

Used for screenshots and for trying the dashboards without running agents:

    uv run python scripts/demo_board.py demo.db
    MSGBOARD_DB=$PWD/demo.db uv run msgboard-watch
    cd web && MSGBOARD_DB=$PWD/../demo.db pnpm dev
"""

from __future__ import annotations

import sys
from pathlib import Path

from msgboard.board import Board


def seed(db_path: Path) -> None:
    if db_path.exists():
        sys.exit(f"{db_path} already exists; pass a new path")
    board = Board(db_path)
    try:
        board.create_board(
            "checkout",
            created_by="lead",
            description="Rewrite of the checkout flow",
            instructions="Work in a git worktree per task. Put the PR link in "
            "the complete_task result.",
        )
        board.create_board(
            "docs", created_by="lead", description="Public API documentation"
        )

        plan = board.post_plan(
            "lead",
            board="checkout",
            tasks=[
                {
                    "key": "cart-api",
                    "title": "Cart API: add, remove and update line items",
                    "body": "REST endpoints under /api/cart. Keep the existing "
                    "session-cart behaviour for guests.",
                    "paths": ["src/api/cart/"],
                    "specs": ["spec/cart_api_spec.rb"],
                    "priority": 3,
                },
                {
                    "key": "tax",
                    "title": "Tax calculation service",
                    "body": "Per-region rates, cached for an hour.",
                    "paths": ["src/services/tax/"],
                    "specs": ["spec/tax_spec.rb"],
                    "priority": 2,
                },
                {
                    "key": "cart-ui",
                    "title": "Cart drawer UI",
                    "paths": ["web/src/components/cart/"],
                    "depends_on": ["cart-api:api-ready"],
                    "priority": 2,
                    "needs_review": True,
                },
                {
                    "key": "payment",
                    "title": "Payment step with saved cards",
                    "paths": ["src/api/payment/", "web/src/routes/checkout/"],
                    "depends_on": ["cart-api", "tax"],
                    "priority": 1,
                },
                {
                    "key": "e2e",
                    "title": "End-to-end checkout tests",
                    "paths": ["e2e/checkout/"],
                    "depends_on": ["payment"],
                },
            ],
        )
        ids = {t["key"]: t["id"] for t in plan["tasks"]}

        board.claim("ada", ids["cart-api"])
        board.post(
            "ada",
            "Endpoints and serializers are in. Writing request specs now.",
            task_id=ids["cart-api"],
        )
        board.raise_signal(
            "ada",
            ids["cart-api"],
            "api-ready",
            note="POST/PATCH/DELETE /api/cart/items are stable; "
            "see src/api/cart/routes.ts for shapes.",
        )

        board.claim("grace", ids["tax"])
        board.post(
            "grace",
            "Region rates for AU and NZ disagree with the finance sheet. "
            "Which one is the source of truth?",
            task_id=ids["tax"],
            kind="question",
        )
        board.post(
            "lead",
            "Finance sheet wins. I've asked them to fix the fixtures.",
            task_id=ids["tax"],
            kind="decision",
        )

        board.claim("linus", ids["cart-ui"])
        board.post(
            "linus",
            "Drawer opens from the header badge; quantity steppers call "
            "PATCH /api/cart/items.",
            task_id=ids["cart-ui"],
        )
        board.complete(
            "linus",
            ids["cart-ui"],
            result="PR #412: cart drawer with optimistic updates",
        )

        docs = board.post_task(
            "lead",
            "Document the cart endpoints",
            paths=["docs/api/cart.md"],
            board="docs",
        )
        board.claim("margaret", docs["task"]["id"])
        board.complete(
            "margaret",
            docs["task"]["id"],
            result="PR #409: cart API reference",
            follow_ups=[
                {
                    "title": "Add request examples for guest carts",
                    "paths": ["docs/api/cart.md"],
                }
            ],
        )
        board.post(
            "lead",
            "Reminder: rebase on main before opening PRs, CI moved to the new "
            "runners this morning.",
            board="checkout",
        )
    finally:
        board.close()


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: demo_board.py <new.db>")
    seed(Path(sys.argv[1]))
