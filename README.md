<p align="center">
  <img src="assets/logo.png" alt="HondaLink Home Assistant integration logo" width="180">
</p>

[![HACS Custom](https://img.shields.io/badge/HACS-Custom-orange.svg)](https://hacs.xyz/)
[![Version](https://img.shields.io/github/v/release/daviddelahoz/ha-hondalink)](https://github.com/daviddelahoz/ha-hondalink/releases)
[![License](https://img.shields.io/github/license/daviddelahoz/ha-hondalink)](LICENSE)
[![Maintenance](https://img.shields.io/maintenance/yes/2026.svg)](https://github.com/daviddelahoz/ha-hondalink)

# HondaLink for Home Assistant

Unofficial Home Assistant custom integration for HondaLink MY21 telematics vehicles.

This integration uses the HondaLink Android app API flow, observed while debugging the app, to discover vehicles, poll vehicle state, and expose supported remote commands in Home Assistant.

> This project is not affiliated with, endorsed by, or supported by Honda. HondaLink is a trademark of its respective owner.

## Features

- Fuel level, range, odometer, oil life, 12V battery status, tire pressure, vehicle speed, and last update sensors
- Door, hood, trunk, window, lights, warning lamp, and remote engine binary sensors
- Lock and unlock entity for supported vehicles
- Buttons for engine start, engine stop, horn, lights, stop horn/lights, and refresh
- Device tracker from vehicle GPS data when returned by the HondaLink API
- Configurable lock and unlock command codes for vehicles or markets that use alternate CIG command names
- Clarity Plug-In Hybrid (`TelematicsPlatform` `2ZSPHEV`): battery level, EV, gas and total range, cabin and outside temperature, plugged in, charging, climate and ignition status, plus remote climate, charging control, live refresh and location (see [Clarity Plug-In Hybrid](#clarity-plug-in-hybrid))

## Status

This is early custom-component work built from a validated HondaLink Android app flow observed during app debugging. It has been tested against a MY21 HondaLink telematics flow, but Honda can change these private endpoints at any time.

## Installation

### HACS

This repository is ready for HACS custom repository installation.

1. In Home Assistant, open HACS.
2. Go to Integrations.
3. Open Custom repositories.
4. Add this repository URL.
5. Choose category `Integration`.
6. Install `HondaLink`.
7. Restart Home Assistant.

### Manual

Copy the integration folder to Home Assistant:

```text
/config/custom_components/hondalink
```

Then restart Home Assistant.

## Setup

In Home Assistant, go to:

```text
Settings > Devices & services > Add integration > HondaLink
```

The config flow asks for:

- HondaLink email
- HondaLink password
- Remote PIN from the HondaLink app
- VIN, optional if the vehicle can be discovered automatically
- Name, optional display name

If auto-discovery returns no vehicles, enter the VIN manually.

## API Flow

The integration currently follows this sequence:

1. Register app client with HIDAS.
2. Generate a HIDAS bearer token.
3. Discover vehicles from `GET /REST/NGT/MyVehicle/1.0`.
4. Poll latest vehicle state from `POST /REST/NGT/CIG/dbd/latest/{VIN}`. Clarity vehicles get the body `{"evInfoRequest": {"reqType": "all_info", "setUnit": {...}}}` instead of `{"fromDate": "", "toDate": ""}`.
5. Send remote CIG commands through `POST /REST/NGT/CIG/{engine}/async/{command}`.
6. Poll command results from `GET /REST/NGT/CIG/{engine}/results/{request_id}`.

### Token Generation

The live HIDAS token endpoint expects these form fields:

```text
username=<email>
password=<password>
description=Android
client_reg_key=<client_reg_key>
```

Earlier app-debugging notes may mention `email` and `device_description`, but those fields are not the confirmed working request shape for the live endpoint.

## Clarity Plug-In Hybrid

Vehicles reporting `TelematicsPlatform` `2ZSPHEV` (2018-2021 Clarity Plug-In Hybrid) use the same dashboard endpoint with the EV request the HondaLink app sends for them. Confirmed on a 2021 Clarity. The integration creates:

- Sensors: battery level, EV range, gas range, total range, cabin temperature, outside temperature, last update, charging level (Level 1 (120 V), Level 2 (240 V) or not charging) and time to full (minutes, while charging; Honda's estimate)
- Binary sensors: plugged in, charging (with the charge schedule as attributes), climate on, ignition on, battery warming (the car is warming its battery instead of charging, in the cold)
- Switches: Climate (remote climate on/off) and Charging (start/stop charging; the car must be plugged in)
- Charge schedule: a Charge schedule switch, Charge schedule start and end times, and Charge schedule ends (When battery is full, or At end time)
- Climate schedule: a Climate schedule switch, a Climate schedule time, and Climate schedule days (Every day, Weekdays or Weekends; a different set made in the HondaLink app shows as Custom)
- A Refresh button, which asks the car for fresh data and its location (the app's Find My Car)
- A device tracker, filled in from the car's last reported location
- A Last remote command sensor showing each command's progress: `Climate on: sending to Honda…`, `Climate on: waiting for the car…`, then `Climate on: success`, `failed`, `no answer from the car`, or `not sent (reason)`. Its `phase` attribute is `sending`, `waiting`, `success`, `failure`, `timeout` or `rejected`, and `finished` is when it ended. Between commands from Home Assistant it shows Honda's report of the latest command, including ones sent from the HondaLink app.

Commands go through Honda's older GTC backend, as in the HondaLink app (see `docs/clarity-protocol.md`). Honda accepts the command right away; the car usually carries it out within a minute. The switches only change once the car reports that it has done it; meanwhile their `waiting_for_car` attribute is `true`, and the integration reads the dashboard every 10 seconds until the car reports back, for up to 3 minutes. Only one command runs at a time. When a command finishes, the integration fires a `hondalink_command_result` event with `command` (`refresh`, `climate_on`, `climate_off`, `charge_start`, `charge_stop`, `charge_schedule` or `climate_schedule`) and `result` (`success`, `failure` or `timeout`), for example to send a phone notification when the car reports failure.

The car decides whether a command can run. Remote climate needs the doors and hood closed and enough charge, and may be refused while charging on Level 1. If commands fail in the HondaLink app too, the problem is between Honda and the car: deactivating the vehicle in the HondaLink app and activating it again (with a new PIN) fixed this on a 2021 Clarity.

Schedule times are shown in Home Assistant's time zone. Honda stores them in UTC, as the app does, so a schedule keeps its UTC time when daylight saving time starts or ends and moves by an hour locally; set it again afterwards if needed. The climate schedule time is the one the HondaLink app shows; the car stores it 30 minutes later. Charge schedule changes are confirmed by the car, like other commands; climate schedule changes are saved on Honda's server and confirmed by reading the schedule back.

Lock, engine and horn/lights entities are not created, as these vehicles do not support them. Honda stopped reporting fuel level, mileage, oil life and warning lamps for 2018-2021 Clarity vehicles in March 2026.

## Options

After setup, open the integration options to change:

- Remote PIN
- Polling interval
- Lock command code
- Unlock command code

The default lock command is `alk`; the default unlock command is `dulk`.

## Troubleshooting

### Download diagnostics

Settings > Devices & services > HondaLink > the three-dot menu > Download diagnostics saves the vehicle's latest dashboard data as JSON, for bug reports. It leaves out your account details, tokens and PIN, the VIN, the vehicle's location and the SIM card's ID, and keeps only model details about the vehicle. Check the file before you post it.

### Could not connect to HondaLink

Restart Home Assistant after updating the custom component, then try setup again. The config flow logs the HondaLink response in a redacted form, so check Home Assistant logs for:

```text
HondaLink connection failed during config flow
```

### Invalid credentials or remote PIN

Confirm that the same email, password, and remote PIN work in the HondaLink mobile app. Some HondaLink accounts may require accepting updated terms or completing account verification in the app before API login succeeds.

### No vehicle discovered

Enter the VIN manually in the setup form. The integration will still try to fetch vehicle details by VIN after login.

### Vehicle not supported (HTTP 400, `0001-01-1151`)

Login and vehicle discovery work, but Honda's dashboard API rejects both the standard and the EV (Clarity) dashboard request. The gateway answers `0001-01-1151` when the request does not match the vehicle's telematics platform. The integration tries both request types once; if both fail, setup stops with a clear message instead of retrying forever.

Support depends on the vehicle's `TelematicsPlatform`, not its model year: a 2025 CR-V reports `MY21`, a 2024 Accord Hybrid `MY23`, and a 2021 Clarity Plug-In Hybrid `2ZSPHEV`.

To help add support, run the read-only probe and attach its output to [issue #4](https://github.com/daviddelahoz/ha-hondalink/issues/4):

```text
python3 tools/hondalink_platform_probe.py
```

It prints your vehicle's `TelematicsPlatform`, the HondaLink features enabled for it, and how the dashboard endpoint responds. It sends no remote commands. `tools/hondalink_clarity_probe.py` does the same for the Clarity requests.

## Security

- This integration stores your HondaLink email, password, and remote PIN in the Home Assistant config entry so it can re-authenticate after token expiry.
- The Honda app `CLIENT_ID` and `CLIENT_SECRET` values are app-level credentials observed from the HondaLink mobile app flow, not user-specific credentials. Honda ships and uses them as part of the mobile app authentication flow, which this integration mirrors.
- Honda may rotate or revoke those app-level credentials at any time. If that happens, authentication can stop working for all users until the integration is updated.
- Do not share logs or diagnostics that include tokens, remote PIN, VIN, or GPS coordinates.
- Remote commands can physically affect your vehicle. Use this only with your own HondaLink account and vehicle.

## Support

<a href="https://www.buymeacoffee.com/daviddelahoz" target="_blank"><img src="https://cdn.buymeacoffee.com/buttons/v2/default-yellow.png" alt="Buy Me a Coffee" style="height: 60px !important;width: 217px !important;" ></a>

## Known Limitations

- Tested against a MY21 telematics HondaLink flow.
- Clarity Plug-In Hybrid: the climate schedule's days can be set to every day, weekdays or weekends from Home Assistant; other sets of days need the HondaLink app. See [Clarity Plug-In Hybrid](#clarity-plug-in-hybrid).
- Support depends on the vehicle's `TelematicsPlatform`, not its model year; see the troubleshooting section above.
- EV fields are exposed only when the Honda dashboard payload returns actual values.
- Lock and unlock command behavior may vary by vehicle, subscription, market, or Honda API changes.
- HondaLink is a private cloud API; reliability depends on Honda's service and endpoint compatibility.

## Local Development

Useful validation commands:

```powershell
python -m py_compile .\api.py .\config_flow.py
```

HACS and hassfest workflow files are included under `.github/workflows/`.
