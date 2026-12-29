# Changelog

## 1.4.0

- This version adds the Home Assistant side of Foyer for Fire TV. The Fire TV app itself is still in review at Amazon and cannot be installed yet. Until it is in the Amazon Appstore, there is nothing to pair on a Fire TV.
- Foyer for Fire TV. When you add Foyer, Home Assistant looks for a Fire TV that has the app, opens the app and pairs it with a match number. A Fire TV does not show up under Discovered by itself. Pairing with a code typed on the TV works as well.
- Add Foyer by hand now searches for Fire TVs before it shows its form, for every owner. That takes two and a half seconds when none answers, and up to about ten when a device answers the search and then stalls. If the search fails, the form opens as before.
- A cast to a Fire TV with Foyer closed opens Foyer, where the search (multicast) reaches the TV. Where it does not, on another VLAN or from a Home Assistant in Docker bridge networking, the TV pairs with a code and shows casts while Foyer is open. While Foyer is open, the TV receives a command as soon as Home Assistant has it: its status request may ask to be held for up to three seconds (`wait=1`).
- A Fire TV shows as "Fire TV app" on its device page, and diagnostics name the platform.
- Nothing else changes for a Roku TV: its requests, its answers and its saved data stay as they were, apart from the platform being saved with the TV's address.

## 1.3.2

- A cover with the device class Door is guarded like a garage door or gate: opening and closing it needs the setting that allows unlocking and a held OK on the TV.
- Stop, where the cover has it, works on a door, garage door or gate without a held OK and with that setting off. The setting that allows control still applies.
- The settings page and README say that a door or garage needs its device class set in Home Assistant.

## 1.3.1

- A TV paired with a code typed on the TV gets its Roku serial number as its unique ID: when the TV first polls after pairing, and, for TVs paired by hand before this update, when Home Assistant loads Foyer. Discovery then knows the TV, and a waiting discovery for it is dismissed (issue 3).
- Discovery of a Roku TV at the address of a TV paired by hand ends as already set up.
- A serial read at a saved address, before the TV itself has polled, counts only until the TV's own poll confirms or corrects it; discovery does not move that entry's address. Pairing an entry again reads the serial again.
- Once a TV paired by hand has its serial, its areas no longer list the Roku integration's entities for that same TV, as for a discovered TV.

## 1.3.0

- Seek-bar pictures. A play command for a video carries `thumbs` (`url`, `step` 10, `w` 320, `h` 180 and, when Home Assistant knows the length, `count`). The TV fetches `<url><n>.jpg` for the frame at n x 10 seconds while seeking (Foyer for Roku 1.0.4 and later). Each frame is made on request by Home Assistant's ffmpeg, one at a time, and a newer request from the same TV drops an older one still waiting. Library files, repackaged files and cast addresses are covered; pictures, sound, announcements and live cameras carry no `thumbs`. The address is a random token that ends when the TV stops playing that video (two minutes after, as for repackaged streams) or with the next cast to that TV. ffmpeg reads only files and http(s) addresses for it.
- A picture, a camera view or a dashboard view cast to a TV also ends that TV's seek-bar token. An announcement leaves it, and the token stays while that TV shows an announcement.
- A video over six hours sends a larger `step` (its length divided by 2160, rounded up) and a `count` computed with it.
- ffmpeg reads a Library file with the `file` protocol only and a cast address with `http`, `https`, `tcp`, `tls` and `crypto` only. A cast address is fetched by the Home Assistant host; its pictures are readable only with the token the TV holds.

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
