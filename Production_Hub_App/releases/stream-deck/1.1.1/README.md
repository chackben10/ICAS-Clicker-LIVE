# Production Hub Stream Deck 1.1.1

This plugin update fixes physical keys, dial rotation, dial presses and touch-strip taps when the running Production Hub predates the development input-monitoring API.

Input monitoring is used only when Hub explicitly advertises it. Older Hub versions send actions through the existing local cue routes. Production Hub Dev retains its acknowledged input-test behavior.

Open `ProductionHub.streamDeckPlugin` in Elgato Stream Deck and confirm the update. Keep the existing Production Hub + XL profile selected. Re-importing the standalone profile is only needed if the profile is missing. The profile retains its 1.1.0 minimum plugin requirement and works with plugin 1.1.1.

Verification includes 45 Node workflow checks and 563 fast regression checks. A read-only diagnostic using this Mac’s actual older Hub state opened the Status page through the patched input handler with no live writes. Physical button operation after installing this update remains to be verified.
