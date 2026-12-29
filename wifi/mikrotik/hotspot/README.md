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
