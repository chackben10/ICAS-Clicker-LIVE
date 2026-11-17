# Production Hub Stream Deck 1.1.0

This folder contains the installable plugin and Stream Deck + XL profile. The Production Hub app also bundles both files and can export them from its Stream Deck page.

## Setup

1. Install the Elgato Stream Deck app on the same Mac as Production Hub and connect the deck by USB.
2. Open `ProductionHub.streamDeckPlugin` and accept the bundled **Production Hub + XL** profile.
3. If the profile does not appear, use Elgato **Preferences → Profiles → Import** and select `ProductionHub-PlusXL.streamDeckProfile`.
4. Select that profile. Open Production Hub and edit the layout, labels, icons, colors, dial assignments and saved choices from its **Stream Deck** page. Click **Apply layout** to save.
5. Enter a required Hub access token in the plugin Connection Settings. Installers do not contain tokens. Re-export from Hub if its local port differs from 1337.

The regular Production Hub app performs live cues. The input monitor and persisted input-test mode are development-only features in **Production Hub Dev**. Production ignores Dev test-mode settings.

The physical bindings stay fixed at 36 keys and six dials; the local Hub configuration supplies their actions and menu content. Layout edits do not require reinstalling the plugin. Internet access is not needed for local deck-to-Hub control; remote OBS/ProPresenter devices still need their local network.

See `VERIFICATION.md` for the release verification scope and outstanding hardware checks.
