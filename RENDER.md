# Deploying the backend to Render

`render.yaml` creates three things: the database, this backend (`medid-api`) and a small daily job (`medid-daily`).
To run everything on your own server instead, follow [DEPLOY.md](DEPLOY.md).

**Use only made-up patients until decisions D1 to D7, the legal check and the outside security test in the plan
are done.** Render has no region in Africa. The setup uses Frankfurt, so the legal adviser must first confirm that
patient data may be kept in Germany. The region can't be changed later.

## Cost

About 28 US dollars a month at the prices shown in December 2026: 7 for the backend, 19 for the database and about
1.50 for its storage, plus a small amount for the daily job. Render shows the current prices before you confirm.

## Before you start

- **Choose the web app's final address**, such as `https://cards.example.org`. It is printed on every card, so it
  can't change later. The backend won't start without it.
- Push this repository to GitHub.

## Set it up

1. In Render, choose **New > Blueprint** and connect the `hospitalCralwerB` repository.
2. Choose the branch that contains `render.yaml`.
3. Enter the web app's address for `PUBLIC_WEB_URL`, starting with `https://`.
4. Check the list and the prices, then choose **Deploy Blueprint**.
5. When it is live, open `https://<backend address>/api/v1/health/`. It should answer `{"status":"ok"}`.
6. Open **medid-api > Shell** and create the first admin:
   `python manage.py create_admin USERNAME "Full Name"`

## Connect the web app

Set these two values where the web app is hosted, then build it again:

| Name | Value |
|---|---|
| `API_ORIGIN` | The backend's address, such as `https://medid-api.onrender.com`, without a slash at the end |
| `INTERNAL_KEY` | Copy it from **medid-api > Environment** in Render |

The hospitals' sync modules send to `https://<backend address>/api/v1/sync/events/`.

## Look after it

- **Keep a copy of `SECRET_KEY` and `INTERNAL_KEY`** in a password manager. Without `SECRET_KEY`, everyone must set
  up their authenticator app again.
- **Backups:** Render can restore the database to any moment in the past 3 days, or 7 days on a Pro workspace. A restore
  makes a new database, so practise it once before real use. Deleting the database deletes its backups too, so also
  download a copy regularly and keep it encrypted somewhere else.
- **Updates:** a push to the chosen branch deploys once the checks on GitHub pass. The database is updated
  automatically.
- **Settings:** change them in `render.yaml`, not in the dashboard, or Render will put the old values back.
- **Monitoring:** have an outside service check the health address every minute and alert a named person.
- **Logs:** Pro workspaces record the address of each request, which may include the names staff search for. Limit
  who can open the Render workspace.
- **Keep one instance.** Rate limits are counted in memory, so more than one needs Redis in `CACHES` first.

Render's free plan isn't suitable, even for a trial with staff: the backend goes to sleep after 15 minutes, so a card
scan could wait about a minute, and the free database is deleted after its 30 days without any backup.

## If it doesn't start

Open **medid-api > Logs**. "Not safe to start" is followed by a list of the settings to fix.
