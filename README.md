# DailyDocuments

A Finder and writing assistant around Fred's Google Docs, Sheets and PDFs (Word and Excel next). Files stay in Google Drive and open in
Google's editor; DailyDocuments keeps an index to find them, drafts new files from his notes, summarizes, answers questions with citations,
proposes changes as comments or copies, and exports PDFs. Part of the Daily suite. Private app behind the website's sign-in.

## Run and change it
```
python3.12 -m venv .venv && .venv/bin/pip install -e ".[dev]"
.venv/bin/python -m pytest                              # unit tests (fake Google)
cd terraform/dailydocuments && terraform init -backend-config=backend.s3.tfbackend && terraform apply   # work2, profile website-deploy
python3 scripts/publish-web.py --push                   # the page at /docs2/dailydocuments/
.venv/bin/python scripts/google-setup.py                # once: your Google OAuth client (then Connect Google on the page)
.venv/bin/python scripts/google-setup.py --check
```
Run Terraform with `env -u AWS_ACCESS_KEY_ID -u AWS_SECRET_ACCESS_KEY`. The CloudFront route `/docs2/dailydocuments/api/*` is added by
`infra/dailydocuments/cloudfront_api_behavior.py` in the website repo.

## Status
- Version 1a: built and tested (unit tests); live in AWS; Google connection waiting for Fred's one-time setup.
- Version 1b: Word, Excel and OneDrive (Microsoft Graph). Designed, not built.

## Docs
Design cards in `Docs/` (open `Docs/index.html`): 001 idea, 002 use cases, 003 the Daily suite, 004 integration use cases, 005 connectors,
006 comparison, 007 requirements, 008 data model. Public copy: https://ffjconsultingllc.com/daily/. How to use it: Docs2 card 056 (private).
