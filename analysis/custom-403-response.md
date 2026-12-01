# Custom 403 response for banned users

How to show users banned by the Galaxy fail2ban jails a page that explains
the block, instead of leaving them with a connection error.

**Status:** proposed, not deployed. The nginx config has been tested in a
container, but the fail2ban action hasn't been tested (see
[Testing](#testing)).

## Why

With fail2ban's default action, the firewall blocks banned IPs before they
reach nginx. Connections are refused or time out, which looks like a Galaxy
outage. One ban can affect a whole institution if its users share a public
IP.

Instead, nginx can return a 403 page that shows the user's IP and who to
contact. In the 3-month backtest, banned IPs made about 9,500 requests a
day. Returning a short response to those requests is a tiny load for nginx,
and none of them reach Galaxy.

## How it works

1. When a jail bans an IP, a custom fail2ban action creates an empty file:
   `/run/galaxy-bans/<jail>/<ip>`.
2. For each request, nginx checks each jail's directory for a file named
   after the client's IP.
3. If there is one, nginx returns a 403 without passing the request to
   Galaxy: JSON for `/api/` requests, and HTML for everything else.
4. When the ban ends, fail2ban deletes the file.

Bans and unbans don't need an nginx reload. Each jail has its own directory,
so when one ban ends, any ban by another jail stays in place. For example,
an IP banned by `galaxy-scan` can also be banned by `recidive`.

## nginx config

Save this as `/etc/nginx/snippets/galaxy-ban-page.conf`. Replace **both**
copies of `SUPPORT_CONTACT` with the support email address or URL. The
messages are in single quotes, so they can't contain apostrophes unless
escaped as `\'`. nginx also treats `$` as the start of a variable name.

```nginx
set $banned "";
if (-f /run/galaxy-bans/galaxy-scan/$remote_addr)      { set $banned html; }
if (-f /run/galaxy-bans/galaxy-malformed/$remote_addr) { set $banned html; }
if (-f /run/galaxy-bans/galaxy-badagent/$remote_addr)  { set $banned html; }
if (-f /run/galaxy-bans/recidive/$remote_addr)         { set $banned html; }

# API clients get JSON instead of HTML.
set $ban_kind "$banned:$request_uri";
if ($ban_kind ~ "^html:/api/") { set $banned json; }

# 470 and 471 are only used inside nginx: clients always get a 403.
if ($banned = html) { return 470; }
if ($banned = json) { return 471; }
error_page 470 = @banned_html;
error_page 471 = @banned_json;

location @banned_html {
    access_log /var/log/nginx/banned.log combined;
    default_type text/html;
    add_header Cache-Control "no-store" always;
    return 403 '<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Access temporarily blocked</title>
</head>
<body>
<h1>Access temporarily blocked</h1>
<p>Galaxy is online, but we have temporarily blocked your IP address
because of suspicious requests. If you share a network with other people,
the requests may not have come from you.</p>
<p>If you think this is a mistake, contact SUPPORT_CONTACT and include
your IP address: <strong>$remote_addr</strong></p>
</body>
</html>
';
}

location @banned_json {
    access_log /var/log/nginx/banned.log combined;
    default_type application/json;
    add_header Cache-Control "no-store" always;
    return 403 '{"err_msg": "Access temporarily blocked because of suspicious requests from your IP address ($remote_addr). If you think this is a mistake, contact SUPPORT_CONTACT."}';
}
```

Include it in **every** `server` block that serves Galaxy, including any for
interactive tools. Put it at `server` level, outside any `location`:

```nginx
server {
    # ...existing config...
    include snippets/galaxy-ban-page.conf;
}
```

If a `server` block relies on `error_page` settings from the `http` block,
copy them into that `server` block. Setting any `error_page` in a `server`
block stops it inheriting them.

Check that log rotation covers `/var/log/nginx/banned.log`.

### Why it's set up this way

Simpler versions failed in testing:

| Simpler version | Problem |
| --- | --- |
| `error_page 403 /banned.html` | The internal redirect runs the ban check again, so nginx shows its own error page. Named locations (`@banned_html`) avoid this. |
| A static HTML file | Banned POST requests get a 405, because nginx doesn't serve static files for POST. Returning the text directly works for any method. |
| `return 403` with `error_page 403 = @banned_html` | Any other 403 from nginx would show the ban page too. Internal codes avoid this. |
| `default_type $variable` | `default_type` doesn't expand variables, so HTML and JSON need separate locations. |

The first and third problems were found using 429, but also apply to 403.

**Keep blocked requests out of `access.log`.** The jails read that file, and
the `app_probe` pattern counts any 4xx response for paths such as
`/workspace`. If blocked requests were logged there, the 403s could lead to
another ban. The separate log also means that log analysis and reports based
on `access.log` won't include blocked requests.

## fail2ban action

Save this as `/etc/fail2ban/action.d/galaxy-ban-page.conf`:

```ini
# Not yet tested: see "Testing" in analysis/custom-403-response.md.
[Definition]
actionstart = install -d -m 0755 /run/galaxy-bans /run/galaxy-bans/<name>
actionban   = touch "/run/galaxy-bans/<name>/<ip>"
actionunban = rm -f "/run/galaxy-bans/<name>/<ip>"

[Init]
name = default
```

Then add this line to **each** of the four jails (`galaxy-scan`,
`galaxy-malformed`, `galaxy-badagent` and `recidive`) in the deployed jail
config:

```ini
action = galaxy-ban-page[name=%(__name__)s]
```

- **Don't set it in `[DEFAULT]`.** It would also replace the firewall action
  for other jails, such as `sshd`.
- **Include `recidive`.** If it still uses the firewall, users banned for a
  week won't see the page. But this also removes its block on other ports:
  see [`recidive` and SSH](#recidive-and-ssh) first.
- **Jail names must match** the directory names in the nginx config. If you
  add or rename a jail, update both.

### `recidive` and SSH

`recidive` reads fail2ban's own log and, by default, counts bans from every
other jail, not just the Galaxy ones. With our settings, three bans in a day
lead to a week-long ban. Its usual action blocks the IP on all ports, but
the 403 action only affects requests to nginx:

| IP banned by `recidive` | Usual action | 403 action only |
| --- | --- | --- |
| Galaxy scanner | Blocked on all ports for a week | Gets the 403 page for a week, but `recidive` doesn't block SSH |
| SSH attacker (banned three times by `sshd`) | Blocked on all ports for a week | Gets the 403 page for a week, but **`recidive` doesn't block SSH** |

The second case is the main concern. The `sshd` jail would still block SSH,
but only for its own ban time, which is usually shorter. The attacker could
try again between bans.

This matters if the host has an `sshd` jail, or another non-web jail, that
feeds into `recidive`. Run `sudo fail2ban-client status` to list the jails.
It matters less if SSH is only open to a VPN or trusted IPs.

If it applies, choose one of these options. **Neither has been tested.**

1. **Use both actions in `recidive` (recommended).** Keep the 403 action and
   add a firewall action that only blocks SSH, plus any other non-web ports
   you want to protect. **Don't include ports 80 or 443**, or users won't
   see the page. The firewall action depends on the host's setup. This
   needs no custom filters, and any IP banned by `recidive` stays blocked
   from SSH, whichever jails triggered the ban.
2. **Use two `recidive` jails.** One only counts bans from the Galaxy jails
   and uses the 403 action. The other covers the remaining jails and keeps
   the all-ports firewall action. This needs custom filters. The second jail
   **must ignore bans from all the Galaxy jails**, including the Galaxy
   `recidive` jail. Otherwise, it could block Galaxy users at the firewall,
   and they wouldn't see the page. If you rename the Galaxy `recidive` jail,
   update its directory in the nginx config too.

## Before deploying

Check these on the Galaxy host:

- **Other jails:** check whether `recidive` covers `sshd` or other non-web
  jails. If it does, choose an option from
  [`recidive` and SSH](#recidive-and-ssh).
- **Client IP:** `$remote_addr` must be the user's real IP and match the IP
  that fail2ban bans. If Galaxy is behind a proxy or load balancer, set up
  nginx's `real_ip` module first. If any clients use IPv6, check that
  fail2ban and nginx write the addresses the same way.
- **Loopback:** keep `127.0.0.0/8 ::1` in `ignoreip`. Interactive-tool
  traffic can reach nginx from `127.0.0.1`, so banning it would block that
  traffic for everyone.
- **Permissions:** nginx workers must be able to access `/run/galaxy-bans`.
  Check any AppArmor, SELinux or systemd restrictions (such as
  `ProtectSystem`) on nginx and fail2ban.
- **Caching:** if `open_file_cache` is on, bans and unbans may take effect
  late.

## Deploying

Deploy this before the trial, ideally with the Ansible role, and on a test
server first:

1. Install the nginx snippet and include it in the `server` blocks. It has
   no effect until there are ban files.
2. Run `sudo nginx -t`, then reload nginx.
3. Install the fail2ban action and update the four jails.
4. Run `sudo fail2ban-client -t`, then restart fail2ban.
5. Check that all four directories exist in `/run/galaxy-bans`.
6. Run the tests below.

## Testing

### Already tested

We tested the nginx config above in an offline `nginx:1.28` container:

- A banned IP gets a 403 with HTML for GET and POST requests, and JSON for
  GET, POST and PUT requests to `/api/`.
- Each of the four jail directories triggers the block, and an IP banned by
  all four gets the same response.
- Bans take effect without an nginx reload, and other IPs aren't affected.
- Other nginx 403 responses still show nginx's own page.
- Blocked requests are logged in `banned.log`, not `access.log`.

We haven't tested the fail2ban action, unbanning, HTTPS, IPv6, or the
config alongside Galaxy's real nginx config.

### Still to test

Use a test server and a client IP that **isn't** in `ignoreip`. Keep a
separate way to access the server. Replace `203.0.113.7` with the client's
IP and `galaxy.example.org` with the test server.

1. Ban the IP from the server, then check that the file exists:

   ```bash
   sudo fail2ban-client set galaxy-scan banip 203.0.113.7
   ls /run/galaxy-bans/galaxy-scan/
   ```

2. From the banned client, check that both requests return a 403, the first
   with HTML and the second with JSON:

   ```bash
   curl -i https://galaxy.example.org/
   curl -i -X POST https://galaxy.example.org/api/tools
   ```

3. On the server, check that both requests are in `banned.log` and not in
   `access.log`.
4. Ban the same IP in `recidive`, then unban it in `galaxy-scan` only. It
   should still be blocked:

   ```bash
   sudo fail2ban-client set recidive banip 203.0.113.7
   sudo fail2ban-client set galaxy-scan unbanip 203.0.113.7
   ```

5. Restart fail2ban. The IP should still be blocked by `recidive`, and the
   files in `/run/galaxy-bans` should match the bans shown by
   `sudo fail2ban-client status <jail>`.
6. Unban the IP in all jails. Its files should be gone, and it should be
   able to access Galaxy without an nginx reload:

   ```bash
   sudo fail2ban-client unban 203.0.113.7
   find /run/galaxy-bans -type f
   ```

7. Repeat steps 1, 2 and 6 for `galaxy-malformed` and `galaxy-badagent`, and
   for an interactive-tool URL.
8. If you used an option from [`recidive` and SSH](#recidive-and-ssh), test
   it too. For option 1, an IP banned by `recidive` should be blocked from
   SSH but still see the 403 page. For option 2, check that Galaxy bans
   don't trigger the all-ports block, but repeated bans by the other jails
   do.

## Limitations

- **Malformed requests** still get nginx's own 400 response, because nginx
  rejects them before checking for bans. Once an IP is banned, its valid
  requests get the 403.
- **Open connections**, including WebSockets and requests already in
  progress, aren't cut off. The ban applies to new requests.
- **Blocked traffic still reaches nginx**, including TLS handshakes. The
  firewall is still the better option for a flood of traffic.
- **Old ban files** can be left behind if fail2ban crashes, which would keep
  those IPs blocked. If a user is blocked but `fail2ban-client status` shows
  no ban in any of the four jails, look for their IP in `/run/galaxy-bans`.
  `/run` is cleared on reboot, and fail2ban should then recreate the files
  for any active bans.

## Rolling back

1. To stop showing the page straight away, remove the `include` lines, run
   `sudo nginx -t`, then reload nginx. This also **stops all blocking** by
   these jails until you finish step 2.
2. To go back to firewall bans, remove the `action` line from the four
   jails, run `sudo fail2ban-client -t`, then restart fail2ban.
3. Check that the jails are using the firewall again. Also check for files
   left in `/run/galaxy-bans` before you include the nginx snippet again.

## Alternatives considered

**fail2ban's `nginx-block-map` action** reloads nginx on every ban and
unban. The backtest averaged about 72 bans a day, which would mean about 144
reloads. After each reload, old workers keep running until their open
connections close, including long uploads. By default, all jails would also
share one map file. If two jails banned the same IP, it would be listed
twice and nginx would reject the config. We confirmed that nginx rejects
duplicate entries.

**Other status codes:**

| Code | Why we didn't use it |
| --- | --- |
| 422 | Means the request's contents are invalid. It's also FastAPI's default for validation errors, and Galaxy's API uses FastAPI. |
| 429 | Means rate limiting, so API clients may keep retrying. |
| 451 | Only for legal restrictions. |
| 503 | Suggests that Galaxy is down, and clients may retry. |
