# Changelog

## 1.2.0

- Resume after a power cut. Each TV registers a resume key and its server address once per launch (`POST /api/foyer/register`). When a TV stops polling while Foyer is still in front, Home Assistant sends it a resume input, at most once a minute. The TV proves it holds the key (`GET` and `POST /api/foyer/resume`) and receives a new token, which replaces the old one. TVs paired before this update keep working and register at their next launch.
- Discovery updates the saved address of a paired TV it finds again.
- Revoking a TV in Configure also removes its resume key and server address.
- A TV cannot register a resume key built from an all-zero client id (HTTP 409, `resume_key_taken`). A TV paired again by hand while its older entry still exists registers normally, and its resume key moves from the older entry to the new one.

## 1.1.3

- The TV connects again when Home Assistant holds a device whose identifier has more than two parts, such as a HomeKit Bridge or Bond device. Before, every status request failed with a server error and the TV kept saying it could not reach Home Assistant.

## 1.1.2

- Foyer shows its own icon on the Devices & services page instead of the grey "icon not available" box.

## 1.1.1

- A cast to a closed app opens Foyer only when Foyer is still the app installed under the paired id. If another app took its place (a side-loaded Foyer replaced in the developer slot), nothing is opened and `tv_wake` shows `not_installed`; pair the TV again.

## 1.1.0

- Foyer Renderer installs as a Home Assistant app (Settings > Apps > App store > Repositories, add this repository). It makes its own secret when none is set.
- Home Assistant offers a running Foyer Renderer app to every paired TV, so no renderer address or secret is typed.
- Renderer 0.5.0: base images pinned to 3.24.

## 1.0.1

- Download diagnostics for each paired TV (Settings > Devices & services > Foyer). The file leaves out pairing keys, the renderer secret, network addresses, titles and entity names.
- Issue forms for problem reports and feature requests.

## 1.0.0

- First release.
