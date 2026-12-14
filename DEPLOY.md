# Deploying Medical ID

Everything runs on one Linux server with Docker: the database, this backend, the web app, the daily
jobs, and Caddy, which gets the HTTPS certificate by itself.

**Don't enter real patients until decisions D1 to D7, the legal check and the outside security test in
the plan are done.** Where the server may be located is part of the legal check.

## You need

- A Linux server with at least 2 CPUs, 4 GB of memory and 40 GB of **encrypted** disk, with Docker and its Compose plugin (Engine 25 or newer)
- A domain name pointing to the server. **Choose it carefully: it is printed on every card and can't change later**
- Ports 80 and 443 open to everyone. Port 22 open only to whoever manages the server

## First time

Put both repositories side by side:

```sh
git clone https://github.com/Ebrima-etech/hospitalCralwerB.git
git clone https://github.com/Ebrima-etech/hospitalCralwerF.git
cd hospitalCralwerB/deploy
sh setup.sh medid.example.org          # writes .env with new secrets
docker compose up -d --build --wait    # takes a few minutes the first time
docker compose exec api python manage.py create_admin USERNAME "Full Name"
```

Copy `deploy/.env` somewhere safe away from the server, such as a password manager. Without it, backups can't be opened.

Then log in at `https://your-domain/login`, set up the authenticator app, choose a password, and add the
health centres and their admins. Create a second system admin, in case the first loses their phone.

## Check it works

- `https://your-domain/api/v1/health/` answers `{"status":"ok"}`. Have a monitoring service check it every minute and alert a named person. It tests the web app, the backend and the database together.
- `docker compose ps` shows every service as healthy. `jobs` turns unhealthy if there has been no backup for 26 hours.
- Print one card, scan it with a phone that uses mobile data, then cancel it and scan again.

## Update

```sh
docker compose exec jobs sh deploy/backup.sh
git -C .. pull && git -C ../../hospitalCralwerF pull
docker compose up -d --build --wait
```

The database is brought up to date automatically. Card scans stop for a short time during the restart, so choose a quiet hour.

## Backups

An encrypted backup is made when the system starts and every 24 hours, and kept for 30 days. They are on the same
server, so **copy them to a second place every day**, for example with a scheduled job on another computer:

```sh
docker compose cp jobs:/backups ./backups-copy
```

Test a restore every three months. This uses a separate, temporary database and doesn't touch the live one:

```sh
docker compose exec db createdb -U medid restore_test
docker compose exec jobs sh -c 'sh deploy/restore.sh "$(ls -t /backups/*.gpg | head -1)" "${DATABASE_URL%/*}/restore_test"'
docker compose exec db dropdb -U medid restore_test
```

To recover on a new server, put the saved `.env` in `deploy/`, then:

```sh
docker compose up -d --wait db
docker compose build api
docker compose run --rm --no-deps -v "$PWD/backups-copy:/restore:ro" --user root jobs \
  sh -c 'sh deploy/restore.sh /restore/FILE.dump.gpg "$DATABASE_URL"'
docker compose up -d --build --wait
```

## If something goes wrong

- `docker compose logs --tail 100 api` (or `web`, `caddy`, `jobs`, `db`)
- "Not safe to start" in the `api` log lists which setting is wrong
- No certificate: check that the domain points to this server and that port 80 is open
- **Never run `docker compose down -v`.** It deletes the database and the backups on the server

## Limits

- One server: if it is down, cards don't open. Details printed on the card still help.
- The backend runs as one process because it counts rate limits in memory. To run several, set up Redis in `CACHES` first.
