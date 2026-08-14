# Hikvision Device Time Checker Automation Script

This repository contains a Python + GitHub Actions automation that checks a Hikvision device every **10 minutes** and corrects its time configuration when it no longer matches the required settings.

## Target configuration

The automation is configured for:

- Device: `http://217.29.138.128:4373`
- Username: `admin`
- Time synchronization mode: `NTP`
- Time zone: `GMT+03:00`
- Hikvision/POSIX time-zone value: `CST-3:00:00`
- NTP server: `51.145.123.29`
- NTP port: `123`
- NTP synchronization interval: `60` minutes
- DST: expected to remain disabled on the device
- Automation schedule: every `10` minutes

The script uses Hikvision ISAPI endpoints to read the current settings and only writes changes when the device no longer matches the configuration above.

## Important: password setup

This repository is public, so the device password is **not stored in the Python code or workflow file**.

Create a GitHub Actions repository secret named:

```text
HIK_PASSWORD
```

Set its value to the administrator password for this Hikvision device.

To add it:

1. Open this repository on GitHub.
2. Go to **Settings**.
3. Open **Secrets and variables**.
4. Select **Actions**.
5. Click **New repository secret**.
6. Name it `HIK_PASSWORD`.
7. Enter the Hikvision `admin` password.
8. Save the secret.

After that, GitHub Actions can authenticate to the device without exposing the password in the public repository or workflow logs.

## How it works

Every scheduled run performs these checks:

1. Connect to the Hikvision device using HTTP Digest authentication.
2. Read `/ISAPI/System/time`.
3. Confirm that `timeMode` is `NTP`.
4. Confirm that the time zone is `GMT+03:00` / `CST-3:00:00`.
5. Read the Hikvision NTP configuration.
6. Confirm that the NTP server is `51.145.123.29`.
7. Confirm that the NTP port is `123`.
8. Confirm that the synchronization interval is `60` minutes.
9. Correct any mismatched setting.
10. Read the device configuration again to verify the final state.

The script prints the password only as `[hidden]` and never logs the actual password.

## GitHub Actions schedule

The workflow is located at:

```text
.github/workflows/check-time.yml
```

It contains:

```yaml
schedule:
  - cron: "*/10 * * * *"
```

This requests a run every ten minutes. GitHub scheduled workflows can occasionally start later than the exact cron minute when GitHub Actions is busy.

You can also run it manually from:

**Actions -> Hikvision Device Time Checker -> Run workflow**

## Run locally

Install dependencies:

```bash
pip install -r requirements.txt
```

### Windows Command Prompt

```cmd
set HIK_PASSWORD=YOUR_PASSWORD
python hikvision_time_checker.py
```

### Windows PowerShell

```powershell
$env:HIK_PASSWORD="YOUR_PASSWORD"
python hikvision_time_checker.py
```

### Linux/macOS

```bash
export HIK_PASSWORD='YOUR_PASSWORD'
python hikvision_time_checker.py
```

The username defaults to `admin`.

## Optional environment variables

You can override the defaults without editing the script:

```text
HIK_DEVICE_URL
HIK_USERNAME
HIK_PASSWORD
HIK_TIME_ZONE
HIK_NTP_SERVER
HIK_NTP_PORT
HIK_NTP_INTERVAL
```

For example:

```powershell
$env:HIK_DEVICE_URL="http://192.0.2.10:8080"
$env:HIK_USERNAME="admin"
$env:HIK_PASSWORD="YOUR_PASSWORD"
$env:HIK_NTP_SERVER="51.145.123.29"
python hikvision_time_checker.py
```

## Security note

Do not commit the Hikvision password directly to this public repository. Keep it in GitHub Actions Secrets. If the device is exposed directly to the public internet, restrict access with firewall/VPN rules where possible.

## Files

```text
.
├── .github/
│   └── workflows/
│       └── check-time.yml
├── hikvision_time_checker.py
├── requirements.txt
└── README.md
```
