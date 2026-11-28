# Production Hub on Stream Deck + XL

Implemented in the `main` source checkout. Native Elgato installation and physical booth operation still require verification. The deck sits at the operator’s seat and connects by USB to the Production Hub Mac. Clear Slide, Camera + Clear Slide, and Service Logo + Clear Slide each fire on one press.

## Local operation

Install Elgato Stream Deck on the Hub Mac. Ship one Production Hub plugin with a bundled + XL profile. The Elgato app runs in the background and owns the USB device. The plugin sends a physical key press to the same local Hub command the browser uses. Hub executes the configured ProPresenter and OBS steps, including scene transition policy, in their configured order. Keep the service profile selected as other apps gain focus. No second service display is needed.

Use the Mac’s loopback address and Hub’s configured port (default 1337). Bundle icons, fonts if needed, and profile assets locally. Start both apps at operator login and allow either launch order. An internet outage still permits local cues as long as Hub and the devices involved are reachable. A separate OBS computer still needs its LAN link. Internet service is also required to deliver the outgoing livestream.

The current page in this checkout uses its own origin when served from Hub’s local IP. As an immediate fallback, open `http://127.0.0.1:1337/remote/control.html` on the Hub Mac. For an OBS dock on the other computer, use `http://<Hub-LAN-IP>:<port>/remote/control.html` after verifying the installed build, the Hub listener’s LAN binding, LAN access settings, and connectivity from OBS. The default listener is loopback-only. Load the deck and browser from a cold start during rehearsal. The actual URL and LAN condition during the original outage are unknown.

## Operator layout

The + XL has four rows of nine LCD keys. The default home page leaves gaps for the eye and hand. Every live action uses a short label and an icon. Folder keys have a folder icon and chevron. Toggles spell out ON or OFF. A red clear symbol is paired with the word “Clear.” Page titles, pending actions, and connection faults are readable in words.

| Row | A | B | C | D | E | F | G | H | I |
|---|---|---|---|---|---|---|---|---|---|
| 1 | Stream Beginning | Camera | Show Slides | Service Logo | Testimonies | Ending Stream | — | NSC Setup | Status |
| 2 | — | Camera + Clear Slide | Clear Slide | Logo + Clear Slide | — | — | — | — | — |
| 3 | Auto-Show | Clicker Can Present | Focus Time | PTZ Auto-Track | Pads | Run Macro | — | — | — |
| 4 | — | — | — | — | Clear Music | — | — | — | — |

The opening and closing cues load the corresponding announcements and OBS scenes. The requested labels are “Stream Beginning” and “Ending Stream”; these cues do not independently start or stop the streaming transport. The three slide clears sit directly below their corresponding top-row cues and run immediately on one press. Clear Music clears the audio layer through `/audio/clear`. Clear Slide alone clears the ProPresenter slide layer. Show the selected logo or macro on the associated run key. Use two-line labels and a full-name view for similar or long names. A check mark in a picker denotes a saved selection. Reserve any on-air indicator for fresh, observed output.

### Menus and dials

- **Logos and macros.** A picker displays current items from Hub with one labeled key per item. Pressing an item saves the selection and returns Home. The next press on Service Logo, Testimonies, or Run Macro executes it. The two logo selections are independent. Use logo UUIDs and the macro identifier supported by the existing API (currently its name). If a saved item disappears, show “Choose logo” or “Choose macro” and require a valid choice.
- **Pads.** Open Pads, choose a playlist, then tap a track to play it immediately. Show the returned Now Playing name and a clearly labeled Clear Pads key. A track’s display label may be shortened while its command uses the original playlist and track names. Stay on the track page so the operator can change musical keys quickly.
- **Navigation.** Back returns one level, Home exits the menu, and Previous/Next page long lists. Keep these keys in the same bottom-row positions on every submenu. Read out the menu name and page count on the strip. Refresh a changed list without moving a different action under an in-progress press. Empty, removed, and unavailable items get explicit feedback.
- **Dials A–C.** Browse service logos, testimony logos, and macros respectively. Dial A controls Service Logo and Logo + Clear Slide; Dial B independently controls Testimonies. Empty logo choices default to Basic Service Logo when available. An empty macro choice defaults to Presentation Macro when available; saved choices are retained. Dial names use two stationary lines instead of a scrolling marquee; long macro names omit the redundant trailing word Macro while preserving the full command identifier and picker label. Turn to browse; pressing a cue uses the exact choice currently displayed on its dial and saves it. Push also saves without running a cue. Tap the corresponding touch-strip segment to open a picker, then tap a named key to save and return Home. Picking an item clears any older dial preview.
- **Dial D.** Adjust Presentation Focus Time in 0.5-second increments, within the page’s 0–3600-second range. Push to apply. The independent enable switch stays on Home.
- **Dials E and F.** Unused: their touch-strip segments are blank, and rotating, pressing, or tapping them has no effect. Status stays on 1I and Pads on 3E.
- **Settings.** Include Refresh Lists, Test Hub, last action/result, PTZ Auto-track, and current presentation controls. OBS Dock Mode, browser size, and light/dark/system theme remain available in the web UI. In the Hub deck editor provide a hardware preview, legible label sizes, and high-contrast colors for the physical equivalent.

## Implementation on main

1. **Prove the local path.** Use a read-only status key first, then rehearse Camera and both clear variants. Check the installed Hub version and OBS integration’s local address. Verify the production Mac runs a compatible Stream Deck app for the + XL. Use the actual deck to check reach, label legibility and six encoder positions.
2. **Bundle a fixed profile and dynamic plugin.** Pre-bind all 36 keys and six encoders to stable slot IDs. Render titles, icons, strip values and virtual menu pages from the Hub layout and local state. One shared connection/state cache serves the whole device. Navigating pages is local. Pressing an action calls Hub once. Install the plugin and accept its bundled profile once on the booth Mac.
3. **Match the browser contract.** Use the configured endpoint dispatcher through the existing local HTTP routes. Reuse its preset match rules, custom steps, delays and error handling. Compare the requests below with the browser in contract tests. Keep deck layout/selection configuration separate from endpoint definitions so editing an existing Hub preset automatically changes what its key does.

| Control | Existing Hub contract |
|---|---|
| Opening, Camera, Show Slides, Service Logo, Testimonies, Closing, Clear Slide, NSC Setup | POST /preset with stream_beginning, camera, show_slides, service_logo, testimonies, ending_stream, clear_slide, or nsc_setup respectively. Service Logo and Testimonies include their own selected service_logo_uuid. |
| Camera + Clear Slide and Logo + Clear Slide | POST /preset?clearslide=true with the matching preset and clearslide flag, plus service_logo_uuid for Logo. Preserve Hub’s configured delay and step order. |
| Logo and macro pickers, Run Macro | GET /service_logos and /macros, then POST /macro for Run Macro. Preserve the page’s macro_name and name payload. |
| Pads | GET /audio/playlists, /audio/tracks?playlist=…, /audio/active. POST /audio/trigger with playlist and track, or POST /audio/clear. |
| Presentation switches and time | GET/POST /auto-show, /clicker-presentation-activation and /presentation-focus-time. Send enabled or debounceSeconds as appropriate and render the accepted value. |
| Status, refresh, last result | GET /health checks Hub reachability. Obtain per-integration status separately and distinguish unknown/stale state. Refresh lists from the same sources as the browser. |

4. **Hub editor.** Use the new Stream Deck sidebar page for setup and layout editing. Show a clickable 4 × 9 preview and six dials. Pick a slot, choose a configured Hub action or menu, set its inputs, short label, icon and color, move it, and preview the result. Make the selected item available as a subtitle. Save locally in the Hub configuration, with persisted, independent deck choices for service logo, testimony logo and macro. Browser choices currently live in each browser’s local storage. Offer explicit defaults during setup. Preview has no live effects. Apply the layout once at a page boundary; after restart, load the last saved layout. A reset restores the factory layout. A volunteer can run the service with the editor closed. Layout edits are saved with a revision check. If a selection changed while editing, Reload before applying again. Reset changes the preview until Apply is pressed. The editor lives directly in the sidebar because Extensions is currently a placeholder outside the active navigation.
5. **Handle interruption.** Observe cached Hub integration state or existing status streams; avoid querying ProPresenter per key. Feed a concise result back to the deck. If a combined cue partially completes, show the completed/failed steps when known and “Check outputs” when ambiguous. Keep independent usable cues available. Reconnect after Hub restart, OBS reconnect, or USB replug, refresh the actual state, and never replay previous presses automatically.
6. **Release and rehearse.** Work in the main checkout. Add plugin input/rendering and Hub contract tests plus feature-matrix coverage. Run the repository fast suite and pre-release quick suite. Exercise the main source under the staging app identity, then rehearse with the physical deck, ProPresenter and OBS outside service before promoting. Test each home action, every picker and pad operation, all switches, and dial/touch equivalents. Record both the ProPresenter and OBS results. Test WAN disconnected with the booth switch powered, including a cold start with WAN disconnected. Separately disconnect only OBS, restart Hub, unplug/replug USB, rename a macro, and change a layout. Pass when local actions work through WAN loss, missing dependencies are named accurately, layout/choices survive restart, and reconnection produces zero duplicate cues. Check the OBS dock fallback on the separate machine.

## First use after delivery

Connect the deck by USB to the Hub Mac, install Elgato Stream Deck and the supplied Production Hub plugin, accept the + XL profile, and select it. In Hub open **Stream Deck**, customize the layout, apply it, and export the setup. The exported plugin uses the current Hub port. Enter an access token through the Elgato property inspector if Hub requires one. Use Test Hub on the deck’s Settings page to check the connection. Choose both logos and a macro using the deck pickers. With the booth in rehearsal, press Camera and verify both outputs, then rehearse Opening Cue, Show Slides, and the three clear actions with a test slide. Close the editor and leave the applications running in the background.


## Export and verification

Pause Stream is a single-press toggle below Status. ON shows a red pause symbol
and ON badge; OFF restores the latest OBS scene requested by a Hub cue or
Auto-Show. While ON, camera, slides, logos, announcements, macros and other Hub
commands continue their ProPresenter work. All Hub OBS scene requests, including
custom transitions, update the resume destination without leaving the pause
scene. Resuming changes OBS only, without replaying ProPresenter actions.

The pause flag and latest Hub scene persist across Hub restarts. Startup and the
existing OBS connection watchdog reassert the hold after reconnecting. Direct
OBS scene changes never become the resume destination. The scene is named
`Pause Stream`, with compatibility for existing profiles whose OBS Scenes list
uses `Stream Pause`. A failed release keeps the hold enabled and reports an
error. Install both the updated Hub and Stream Deck plugin 1.2.0; keep the
existing Elgato profile. Existing layouts receive the new key only if the slot
below Status is blank. Otherwise choose **Pause Stream** for a key in Hub's
Stream Deck editor and Apply layout. Existing custom keys are preserved.

To export from source without launching the app, run the following from the repository root. The destination below is an ignored build-output directory.

```sh
python3 Production_Hub_App/scripts/export_stream_deck.py testing/benchmarks/outputs/stream-deck
```

Open `ProductionHub.streamDeckPlugin` in Elgato Stream Deck and accept its bundled + XL profile. The separate `ProductionHub-PlusXL.streamDeckProfile` export is available if a manual profile import is needed. Select the service profile and keep it selected as other apps gain focus. An updated Hub source session or application build is required for the new API routes. Exported packages include the current local port, source, profile, icons, and touch-strip layout. They exclude access tokens.

For later button edits, use **Apply layout** in Production Hub. The installed plugin updates automatically without exporting or reinstalling. **Export setup** in the editor also saves edits first and writes a `stream_deck.json` layout backup beside the installers. If saving fails, export stops and shows the error. The Elgato profile supplies fixed slot bindings; custom button assignments, dial choices and colors are stored in Hub's layout, so transferring only the Elgato profile does not transfer those edits.

Automated verification covers each browser-equivalent command, independent pickers, pads, toggles, PTZ pending cancellation, menu paging, dial push/turn/touch, reconnect without replay, SDK registration/key/strip events, revision conflicts, malformed layouts, persisted selections, and editor preview/apply. The editor was also rendered offscreen and visually inspected. The focused API, SDK-entry, VISCA, editor, inventory and workflow run passed 26 Python tests, including 24 Node workflow scenarios. Separate event-loop cancellation and persistence-failure checks passed.

The full test environment blocks local listening sockets. The final fast suite reported 553 passes and seven existing socket-test failures. The quick Python suite reported 568 passes and the same seven failures. Browser startup and Swift sandbox execution were blocked. Live preflight terminated when macOS denied MIDI client creation. Elgato Stream Deck and the physical + XL were unavailable on this machine. These results do not validate installation, actual key images, physical camera motion, or operation during an actual WAN outage. Complete the booth rehearsal before promoting an updated production app.

## References

- [Elgato Stream Deck + XL hardware and system requirements](https://www.elgato.com/us/en/explorer/products/stream-deck/stream-deck-plus-xl-streamline-your-productions/)
- [Elgato SDK bundled profiles](https://docs.elgato.com/streamdeck/sdk/guides/profiles/)
- [Elgato SDK key titles and images](https://docs.elgato.com/streamdeck/sdk/guides/keys/)
- [Elgato SDK dials and touch-strip feedback](https://docs.elgato.com/streamdeck/sdk/v1/guides/dials/)
- Repository references include root `control.html`, `production_hub/api/server.py`, `production_hub/core/config/defaults.py`, `production_hub/api/routes/presets.py`, and `production_hub/ui/pages/extensions_page.py`. Package paths are relative to `Production_Hub_App/`.

## Paired Cues visual design

Keys use large category-colored icons with dark surfaces. Stream Beginning and NSC Setup are yellow/orange; Status is grey. Only Camera + Clear Slide and Logo + Clear Slide have a bottom + Clear Slide band, with their base cue as the title. Clear Slide and Clear Music use a full red treatment. Service Logo, Testimonies, Logo + Clear Slide, and Run Macro display their current selected names. The macro touch-strip segment uses a purple accent; its names remain stationary on two lines. Unused keys and dials are blank.

## Pads screen cleanup

Pad playlists use purple folder tiles. Recognizable musical-key track names use large note labels; only display labels lose their audio file extensions, while trigger requests retain the complete playlist and track identifiers. Pads pages keep a fixed bottom row: Back/Playlists (4A), Home (4B), Previous (4C), Next (4D), Clear Music (4E), playlist/page details (4F), reported Now Playing (4G), and Refresh (4H). Unavailable paging controls are dimmed and inactive. Failed track loading shows Tracks unavailable / Check ProPresenter with a refresh action. No audio is started by navigating or refreshing. The active audio endpoint accepts plain names and legacy item-prefixed names. Each active touch-strip section has its own color: Service Logo blue, Testimonies teal, Macro purple, Focus Time amber. Dials E/F stay blank.

## Matching logo, macro and Status menus

Logo and macro pickers use blue Service Logo tiles, teal Testimony Logo tiles and purple Macro tiles, with name-focused text and a Selected badge. Their bottom row uses Back, Home, Previous, Next, page details, current selection and Refresh, with unavailable paging dimmed. Choosing a tile saves its original identifier and returns Home without running a cue. Status shows separate Hub, ProPresenter, OBS, scene, tracking and last-action tiles; cached integration states become Unknown if Hub disconnects. Status refresh does not send output cues.

## Hub editor and physical input verification

The Stream Deck page edits key actions, labels, icons, backgrounds, optional per-key accents, positions, dial assignments, saved logo/macro/playlist choices and shared picker/dial color families. Apply persists changes with a revision check; the plugin reads them from Hub. Names of source logos/macros remain managed by Hub Input Lists.

When Production Hub runs from source, the Live input monitor receives every physical key-down, dial turn, dial push and touch-strip tap, including unused controls. It shows Hub receipt time, row/column or dial letter, input, current page, displayed action and handling result. Coverage counts are separate for all 36 keys, six dials and six touch areas. Logs are bounded and do not include tokens or endpoint inputs. Clear input check resets the monitor.

Input-test mode is persisted separately and shown on the strip. It permits local menu navigation and browsing but blocks cue, clear, audio and focus-time writes. Picker selection in test mode returns Home without saving. Receipt in Hub is distinct from a successful downstream action. Turn input-test mode off to test live cues. When running from source, the plugin requires an input acknowledgement before handling a physical event; duplicate acknowledged event identifiers are not executed twice.

## Production release

The installed Production Hub app includes this editor and a bottom setup helper. The signed app bundles both installers; versioned copies and setup instructions live under `releases/stream-deck/1.1.0/`. Production has no live input monitor or monitor timer, ignores the separately persisted Dev test-mode setting, and handles cues directly. Running from source retains the monitor and input-test workflow. See the release verification document for the distinction between automated software checks and outstanding booth rehearsal.
