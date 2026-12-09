# Try the app from your phone (same Wi-Fi, sandbox data only)

On your phone, `localhost` means the phone itself, so it can't open `demo.localhost:5173`.
Instead, the phone opens your Mac's Wi-Fi address through a name like
`demo.192-168-1-23.nip.io`. nip.io is a free public name service that answers
"192-168-1-23" with the address 192.168.1.23, so the company subdomain still works.

Only do this on your own home Wi-Fi, and only with a sandbox company: the connection is plain
http, so anyone on the same network could read the traffic and open the sign-in page.

## 1. Find your Mac's Wi-Fi address

```bash
ipconfig getifaddr en0        # e.g. 192.168.1.23
```

Write it with dashes instead of dots: `192-168-1-23`.

## 2. Change two lines in `.env`

```
PARTTRAIL_BASE_DOMAIN=192-168-1-23.nip.io
PARTTRAIL_PUBLIC_SCHEME=http
```

Keep `PARTTRAIL_PUBLIC_PORT=5173`.

## 3. Restart both servers

```bash
# Terminal 2 (stop the old one with Ctrl+C first)
cd ~/sanabhTech/partTrail && set -a; source .env; set +a && make api

# Terminal 3
cd ~/sanabhTech/partTrail/frontend && npm run dev:phone
```

If macOS asks whether "node" may accept incoming connections, click **Allow**.

## 4. Open it

On the phone (and on the Mac too, if you like): `http://demo.192-168-1-23.nip.io:5173`

Sign in again. Sign-ins belong to each address, so the one from `demo.localhost` doesn't carry
over. Your company, its data and its QuickBooks connection are all still there.

## Good to know

- **Connect QuickBooks from the Mac, not the phone.** Intuit sends the browser back to
  `localhost:8000`, which only exists on the Mac. Once it's connected, the phone works as usual.
- **"Can't find server" on the phone:** some routers block names that point to home addresses.
  Try the phone's mobile hotspot with the Mac joined to it, or switch the router's
  DNS rebinding protection off for nip.io.
- **Your Mac's address changed** (new network or router restart): repeat steps 1–3.
- **Back to normal:** set `PARTTRAIL_BASE_DOMAIN=localhost`, delete the `PUBLIC_SCHEME` line,
  and use `make web` again. That stops the app being reachable from other devices.
- Stop the servers (Ctrl+C) when you're done testing.
