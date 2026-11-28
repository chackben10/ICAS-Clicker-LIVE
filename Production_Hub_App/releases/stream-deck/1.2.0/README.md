# Production Hub Stream Deck 1.2.0

Adds the **Pause Stream** toggle. Install the accompanying updated Production
Hub app as well as this plugin. Open `ProductionHub.streamDeckPlugin` in Elgato
Stream Deck to update the plugin. Keep your existing Production Hub + XL
profile; importing the standalone profile is needed only when it is missing.

The new key appears directly below Status when that slot is unused. Custom keys
are preserved. You can assign **Pause Stream** to any key in Hub's Stream Deck
editor, customize its label/background, and click **Apply layout**.

Press once to hold OBS on **Pause Stream** (or **Stream Pause** in older booth
profiles). The key shows a red pause symbol and ON badge. Hub cues continue in
ProPresenter while their OBS scene requests update the resume destination.
Press again to resume to the latest Hub-selected scene. No ProPresenter cue is
replayed. Pause and the resume destination survive Hub restarts and OBS
reconnects. Direct OBS scene changes do not change the resume destination.

Automated tests cover presets, clear-slide variants, custom transitions,
Auto-Show actions, restart/reconnect, failed writes, failed OBS requests,
concurrent API/automation loops, layout migration and single-press plugin
behavior. Live booth verification remains required before production use.
