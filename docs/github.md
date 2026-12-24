# GitHub collaboration and publication

Organization: `zoo-ai-labs`. Repository: `fin-tiger-ai`. Product display name: **FinTiger AI**.

Use one Git repository at the product root. Do not initialise nested repositories in either application. The integration prepares local source and does not create a remote repository, commit secrets or push code.

Before publication:

1. Choose and add an appropriate LICENSE after confirming code/asset rights. No license was selected automatically.
2. Review the file list, scan for secrets, and check which historical documents/reports may be public. Ignore rules are not a proof that source files contain no credentials.
3. Confirm private .env files, dependency directories, build files, personal assignments and local reports are excluded. Do not upload this entire local directory as an unreviewed archive.
4. Create the GitHub repository and authenticate using your own account. The repository name and local directory do not rename Python import packages.

For the initial backend contribution, the root `.gitignore` explicitly excludes `/front-tiger-ai/` at the current owner's request. It also excludes local configuration, dependency directories, reports, historical `*.before-*` files and private exports. Frontend files remain available locally and are not deleted. Do not use `git add -f` to bypass these publication boundaries.

The frontend's original author contributes in a separate branch. In that branch they remove the `/front-tiger-ai/` rule from the root `.gitignore`, add their reviewed frontend source (including `server/`, tests and lockfile), and open a pull request. The author makes the commit using their own Git identity. Private frontend configuration and `node_modules` remain ignored. After that PR is merged, normal frontend edits are tracked; do not restore the frontend ignore rule.

Your collaborator clones the same repository, creates a branch, adds `front-tiger-ai/` including `server/`, package-lock, tests and configuration examples, then opens a pull request. Private configuration and dependencies are recreated locally. Root commands detect missing frontend source and suggest `make backend` while it is pending.

Do not share GitHub tokens, provider keys or private environment files as part of source delivery. Model credentials are not frontend application API keys. Review changes before merging, particularly shared startup files and API integration.

## First backend publication

After reviewing the candidate files and sanitising examples, run from the product root:

```bash
git add --dry-run -- . ':(top,exclude)front-tiger-ai/**'
git add -- . ':(top,exclude)front-tiger-ai/**'
git diff --cached --stat
git diff --cached
```

Check that these commands produce no filenames:

```bash
git diff --cached --name-only -- front-tiger-ai/
git diff --cached --name-only -- backend-tiger-ai/smart_money_agent/.env backend-tiger-ai/data_etl/.env front-tiger-ai/.env.local
```

Only after that review, commit and push to the existing empty repository:

```bash
git commit -m "Add FinTiger AI backend and shared project files"
git remote add origin https://github.com/zoo-ai-labs/fin-tiger-ai.git
git push -u origin main
```

The remote command assumes no `origin` exists. If the remote repository already has commits, fetch and integrate them first; do not force-push over other contributions. GitHub authentication is configured separately. These documented commands have not been executed by the publication-preparation changes.

## Credential boundaries

Only reviewed `.env.example` templates are publishable; configure real model-provider keys, Langfuse secret keys, Dune keys, database passwords and application access keys in ignored local files. `.gitignore` excludes whole untracked files and cannot redact individual lines or remove committed history. Never use ignored configuration as a public template by renaming it.

The application contains explicit development-only credential defaults and tests with dummy keys. Current private local settings reuse some development defaults. Treat those defaults as public: generate unique application keys and database passwords before exposing any service outside the trusted local environment. This publication preparation does not rotate running credentials, change the private `.env` files, contact providers or modify database users.

Wallet fixtures are marked synthetic in their manifest and remain part of the source distribution. They are different from real conversation exports, database dumps and private experiment reports, which must remain local. This scan is a best-effort source check, not a guarantee against all secret formats or future additions.
