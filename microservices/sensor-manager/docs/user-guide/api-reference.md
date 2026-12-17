# API Reference

Base path: `/api/v1`. The OpenAPI schema is served at `/openapi.json` and the interactive
documentation at `/docs`.

## GET /health

Returns `{"healthy": true}` when the service is running.

## GET /sensors

Returns all USB cameras (enumerated on each request), ONVIF cameras (from the latest
WS-Discovery sweep) and GigE Vision cameras (from the latest Aravis sweep). ONVIF profiles
loaded earlier are preserved.

```json
[
  {
    "device_id": "usb-camera-integrated-camera-0",
    "device_name": "Integrated Camera",
    "device_type": "USB",
    "details": {
      "device_path": "/dev/video0",
      "best_capture": {
        "fourcc": "MJPG",
        "width": 1920,
        "height": 1080,
        "fps": 30.0
      }
    }
  },
  {
    "device_id": "network-camera-192.168.1.100-80",
    "device_name": "ONVIF Camera 192.168.1.100",
    "device_type": "NETWORK",
    "details": {
      "ip": "192.168.1.100",
      "port": 80,
      "profiles": [],
      "best_profile": null
    }
  },
  {
    "device_id": "gige-camera-basler-aca1300-30gm-21234567",
    "device_name": "Basler acA1300-30gm",
    "device_type": "GIGE",
    "details": {
      "ip": "192.168.10.20",
      "vendor": "Basler",
      "model": "acA1300-30gm",
      "serial": "21234567",
      "current_capture": {
        "pixel_format": "Mono8",
        "width": 1280,
        "height": 1024,
        "fps": 30.0
      }
    }
  }
]
```

For `GIGE` sensors, `vendor`, `model`, `serial` and `current_capture` are `null` when the camera
could not be opened (for example, because another application controls it).

| Code | Description                             |
| ---- | --------------------------------------- |
| 200  | List of sensors (possibly empty)        |
| 500  | `{"message": "..."}` – unexpected error |

## GET /sensors/{sensor_id}

Returns a single sensor. If the sensor is not cached yet, discovery is refreshed once.

| Code | Description                                                               |
| ---- | ------------------------------------------------------------------------- |
| 200  | Sensor                                                                    |
| 404  | Sensor not found                                                          |
| 422  | Invalid `sensor_id` (allowed characters: `A-Z a-z 0-9 . _ : -`, max. 256) |

## POST /sensors/{sensor_id}/profiles

Connects to an ONVIF camera and reads its media profiles. On success, the credentials are kept in
memory for as long as the camera stays discovered (see `GET /sensors/{sensor_id}/rtsp-url`). A
failed request leaves previously loaded profiles and credentials unchanged.

Request body (`username` and `password` up to 256 characters each):

```json
{ "username": "<user>", "password": "<password>" }
```

Response:

```json
{
  "camera": {
    "device_id": "network-camera-192.168.1.100-80",
    "device_name": "ONVIF Camera 192.168.1.100",
    "device_type": "NETWORK",
    "details": {
      "ip": "192.168.1.100",
      "port": 80,
      "profiles": [
        {
          "name": "MainStream",
          "rtsp_url": "rtsp://192.168.1.100:554/stream1",
          "resolution": "1920x1080",
          "encoding": "H264",
          "framerate": 30,
          "bitrate": 4096,
          "ptz_supported": true
        }
      ],
      "best_profile": {
        "name": "MainStream",
        "rtsp_url": "rtsp://192.168.1.100:554/stream1",
        "resolution": "1920x1080",
        "encoding": "H264",
        "framerate": 30,
        "bitrate": 4096,
        "ptz_supported": true
      }
    }
  }
}
```

| Code | Description                                                                   |
| ---- | ----------------------------------------------------------------------------- |
| 200  | Profiles loaded                                                               |
| 400  | `sensor_id` is not a valid network camera identifier or camera not discovered |
| 401  | Credentials rejected by the camera                                            |
| 404  | Camera not reachable                                                          |
| 422  | Invalid request body                                                          |
| 500  | Unexpected ONVIF error                                                        |

`ptz_supported` is `true` for profiles with an ONVIF PTZ configuration, which can be controlled
with the `/sensors/{sensor_id}/ptz/*` endpoints.

## GET /sensors/{sensor_id}/rtsp-url

Returns the RTSP URL of an ONVIF profile with the credentials stored by
`POST /sensors/{sensor_id}/profiles` embedded as percent-encoded `user:password@`. Any userinfo
reported by the camera is replaced. The optional `profile` query parameter (up to 256 characters)
selects a profile by name; the best profile is used when it is omitted.

```json
{
  "profile": "MainStream",
  "rtsp_url": "rtsp://<user>:<password>@192.168.1.100:554/stream1"
}
```

The response contains a secret and is sent with `Cache-Control: no-store`. The API has no
authentication, so do not expose the service to untrusted networks.

| Code | Description                                                         |
| ---- | ------------------------------------------------------------------- |
| 200  | Authenticated RTSP URL                                              |
| 400  | `sensor_id` is not a network camera identifier                      |
| 404  | Camera not discovered, profile not found or profile has no RTSP URL |
| 409  | Profiles (and credentials) of the camera were not loaded            |
| 422  | Invalid `sensor_id` or `profile`                                    |
| 500  | Unexpected error                                                    |

## PTZ control

The PTZ endpoints control ONVIF cameras that conform to the ONVIF PTZ Service 2.0. They use
the credentials stored by `POST /sensors/{sensor_id}/profiles`, so the profiles of the camera
must be loaded first. The ONVIF session is kept open between requests and is dropped when the
profiles are loaded again, the camera disappears from discovery or a request fails. Requests to the
camera time out after 10 seconds and are then reported as `404 Camera not reachable`.

The optional `profile` parameter selects the ONVIF profile by name (up to 256 characters). When
it is omitted, the best profile is used if it supports PTZ; otherwise the first profile with
`ptz_supported: true` is used.

Values use the ONVIF generic coordinate spaces, which cameras use by default:

| Value                | Pan     | Tilt    | Zoom                  |
| -------------------- | ------- | ------- | --------------------- |
| Position (absolute)  | -1 to 1 | -1 to 1 | 0 (widest) to 1       |
| Translation (offset) | -1 to 1 | -1 to 1 | -1 to 1               |
| Speed                | 0 to 1  | 0 to 1  | 0 to 1                |

The PTZ configuration of a camera can restrict the absolute positions, for example limit zoom to
its optical range (`PanTiltLimits` and `ZoomLimits`). The limits are read once per ONVIF session
and reported as `limits` by `GET /sensors/{sensor_id}/ptz/status`. Absolute moves outside them
are rejected with `400`; positions within `0.001` of a limit are moved onto it, because cameras
report rounded limits (for example `0.49995`).

Positive pan moves right and positive tilt moves up. A translation is a fraction of the full range
of the axis, so a pan offset of `0.1` usually changes the reported pan position by `0.2` (the pan
position range is 2 wide), while a zoom offset of `0.1` changes the zoom position by `0.1`. Moves
return as soon as the camera accepts the command. Use `GET /sensors/{sensor_id}/ptz/status` to follow the movement.

Error responses of all PTZ endpoints:

| Code | Description                                                                |
| ---- | -------------------------------------------------------------------------- |
| 400  | Not a network camera, profile without PTZ, or position outside the limits  |
| 401  | The camera rejected the stored credentials (load the profiles again)       |
| 404  | Camera not discovered, profile not found or camera not reachable           |
| 409  | Profiles (and credentials) of the camera were not loaded                   |
| 422  | Invalid `sensor_id`, `profile` or request body (for example, out of range) |
| 500  | Unexpected error                                                           |
| 502  | The camera rejected the PTZ request (ONVIF fault)                          |

### GET /sensors/{sensor_id}/ptz/status

Returns the current position, the position limits and the movement state (`IDLE`, `MOVING` or
`UNKNOWN`; `null` if the camera does not report it). The `profile` query parameter is optional.
If the PTZ configuration cannot be read, `limits` contains the generic ranges.

```json
{
  "profile": "MainStream",
  "position": { "pan": 0.25, "tilt": -0.1, "zoom": 0.0 },
  "limits": {
    "pan": { "min": -1.0, "max": 1.0 },
    "tilt": { "min": -1.0, "max": 1.0 },
    "zoom": { "min": 0.0, "max": 0.5 }
  },
  "pan_tilt_move_status": "IDLE",
  "zoom_move_status": "IDLE",
  "error": null,
  "utc_time": "2026-12-16T08:00:00Z"
}
```

### POST /sensors/{sensor_id}/ptz/relative-move

Moves the camera by an offset from its current position (ONVIF `RelativeMove`). Omitted axes of
`translation` do not move. `speed` and `profile` are optional. Returns `204 No Content`.

```json
{ "translation": { "pan": 0.1, "tilt": 0.0, "zoom": 0.0 } }
```

### POST /sensors/{sensor_id}/ptz/absolute-move

Moves the camera to a position (ONVIF `AbsoluteMove`). All axes of `position` are required and
must lie within the `limits` of the profile. `speed` and `profile` are optional. Returns
`204 No Content`.

```json
{
  "profile": "MainStream",
  "position": { "pan": 0.0, "tilt": 0.0, "zoom": 0.5 },
  "speed": { "pan": 1.0, "tilt": 1.0, "zoom": 1.0 }
}
```
