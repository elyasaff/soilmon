# soilmon – Be'er Milka soil logger report

`soilmon.py` downloads the logger data, cleans it and builds one interactive HTML report.
On GitHub it runs every hour by itself and publishes the report at

    https://<your-username>.github.io/<repository-name>/

The report page is public (anyone with the address can open it). The server password is
not: it is kept in GitHub Secrets and never appears in the files or in the logs.

## One-time setup on GitHub (about 30 minutes)

1. **Account.** Sign up at github.com (free) if you don't have an account.

2. **New repository.** Top-right **+** → **New repository**.
   - Name: e.g. `soilmon` (this becomes part of the address).
   - Visibility: **Public** (GitHub Pages is free only for public repositories).
   - Tick nothing else → **Create repository**.

3. **Upload the files.** On the new, empty repository page click **uploading an existing file**,
   then drag in everything from this folder, including the `.github` folder.
   **Use the `config.toml` from this folder, not your local one** – this copy has the user
   name and password left empty. → **Commit changes**.
   Check that `.github/workflows/report.yml` appears in the file list. If the `.github`
   folder did not upload: **Add file → Create new file**, type the name
   `.github/workflows/report.yml`, paste the file's contents, **Commit changes**.

4. **Secrets (the server login).** **Settings → Secrets and variables → Actions →
   New repository secret**, twice:
   - Name `SOILMON_USER`, value: the server user name
   - Name `SOILMON_PASSWORD`, value: the server password

5. **Turn on Pages.** **Settings → Pages → Build and deployment → Source: GitHub Actions**.

6. **First run.** **Actions** tab → **Build soil report** (left) → **Run workflow** → **Run workflow**.
   After 1–2 minutes it should show a green tick; click the run to see the page address.
   From then on it runs by itself every hour at about :17.

## Day to day

- **Changing settings** (depths, events, alert limits): edit `config.toml` on GitHub
  (open the file → pencil icon → **Commit changes**). The next run uses it; to see it
  at once, run the workflow by hand (step 6).
- **Updating the code**: open `soilmon.py` → **…** → **Upload files** / or drag the new
  file onto the repository page → **Commit changes**.
- **If a run fails** GitHub emails you. Open the run on the Actions tab to read the message
  (most often the data server was unreachable; the next hour usually succeeds).
- **60-day rule.** GitHub pauses scheduled runs in a public repository after 60 days with
  no commits. You get an email first; one click on **Enable workflow** (Actions tab)
  restarts it. Any edit to a file also resets the clock.

## Running it on your own computer

Nothing changes: `run_windows.bat` (report) and `run_explorer_windows.bat` (explorer).
Keep your own copy of `config.toml` with the user name and password filled in, outside the
GitHub upload, or leave them empty and set the environment variables
`SOILMON_USER` and `SOILMON_PASSWORD` instead.

Options: `python soilmon.py --file some.csv` (use a local file), `--no-download`
(use the last download), `--days 30` (only the last 30 days), `--no-open`.
