"""Print the API route tables for docs/API_SPECIFICATION.md from the live OpenAPI schema."""

from app.main import app


def main() -> None:
    groups: dict[str, list[tuple[str, str, str]]] = {}
    for p, ops in app.openapi()["paths"].items():
        tag = p.split("/")[2] if p.startswith("/api/") else "ops"
        if tag == "orgs" and p.count("/") > 3:
            tag = "orgs/" + p.split("/")[4]
        for m, o in ops.items():
            groups.setdefault(tag, []).append((m.upper(), p, o.get("summary", "")))
    for g in sorted(groups):
        print(f"\n### {g}\n\n| Method | Path | Summary |\n|---|---|---|")
        for m, p, s in groups[g]:
            print(f"| {m} | `{p}` | {s} |")


if __name__ == "__main__":
    main()
