# CCH MikroTik HotSpot portal

This folder contains the branded RouterOS HotSpot login page and the official CCH SVG logo.

## Files to upload to the MikroTik HotSpot directory

- `login.html`
- `img/cch-logo.svg`
- RouterOS-provided `md5.js` (keep the file generated/provided by the router package)

## Authentication contract

The page submits the voucher code as both the HotSpot username and password. The router must therefore have a HotSpot user with exactly that username/password pair before the guest can authenticate. The page does not validate a voucher against Django and does not provision router users.

The current HMS Wi-Fi backend is still the development backend. Do not deploy this page as a live guest service until the RouterOS backend has been implemented and tested against the actual RB5009 configuration. The page expects RouterOS CHAP support and its standard `md5.js` file.

## Deployment safety

- Keep the router management/API interface inaccessible from guest Wi-Fi.
- Permit API-SSL only from the HMS server's fixed LAN address.
- Do not put router credentials in this repository.
- Configure a valid certificate and stable portal DNS name before enabling HTTPS captive-portal redirection.
- Test expiry, checkout revocation, multi-device limits and session disconnection on a non-production test voucher first.

## HMS RouterOS API backend (implementation stage)

The optional RouterOS backend is implemented in `wifi/services/mikrotik.py`.
It is deliberately not enabled by default. The default remains the development
backend until the API-SSL connection is tested from the HMS server.

Install the optional dependency in the active virtual environment:

```bash
pip install -r requirements-wifi.txt
```

Configure these environment variables on the HMS server (do not put values in
source control):

- `WIFI_BACKEND=mikrotik`
- `CCH_MIKROTIK_HOST` — the router's reachable management IP
- `CCH_MIKROTIK_USERNAME`
- `CCH_MIKROTIK_PASSWORD`
- `CCH_MIKROTIK_API_PORT=8729`
- `CCH_MIKROTIK_VERIFY_SSL=true`

Create a dedicated RouterOS API user with only the permissions needed for
HotSpot user and active-session management. Restrict the API-SSL service to
the HMS server's fixed LAN IP in RouterOS firewall rules. Use a trusted
certificate before enabling certificate verification; do not disable
verification as a permanent production workaround.

The initial adapter provisions and disables `RadiusAccount` users and can
disconnect matching active HotSpot sessions. Guest `WiFiVoucher` lifecycle
synchronisation, RouterOS profile/rate mapping, trusted-device bypass and
device-count enforcement are separate integration steps and are not yet
claimed as complete. Do not switch the production server to this backend yet.
