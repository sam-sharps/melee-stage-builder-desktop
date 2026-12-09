# Play a friend's saved stages

Both players use the same native Stage Builder release and complete asset pack. Save each stage in the local editor before connecting. Open **Play online**, host on one machine and join from the other. The game exchanges the two libraries as part of connecting.

In the shared stage picker, use **Your stages** or **Friend's stages**. P1 identifies the host and P2 the guest on both screens. Either controller can browse the shared picker and select a stage. The two libraries can contain stages with identical names or editor IDs. Choose the owner’s folder to play the intended version. Both libraries stay available for the next match.

## What travels over the connection

Each player exports the latest valid bank from their native editor save. The payload contains bounded MSBE stage data, including template references, saved geometry, stage names and music choices. The encoder removes personal component favorites, the previous save generation and unused bank space. A library occupies at most 32 KiB on the wire. Each machine resolves the stage’s art, audio and behavior from its already verified installation.

Protocol 19 sends the two libraries concurrently over the keyed reliable channel after the rules handshake. The receiver verifies the length, digest, file structure and canonical encoding. Both sides acknowledge both digests in host/guest order and agree on the frame that starts shared play. Public matchmaking queues keep these personal libraries private.

## Local and session saves

The stage picker scopes every saved stage to its owner. Switching owners installs the selected bank in memory on both machines. It preserves any shared edits to the previous owner’s library for the rest of the session. Both players’ local save files remain available when they return to offline play. Session edits do not automatically become personal copies.

This exchange supports locally saved in-game editor stages built on the common complete asset pack. A separately exported console ISO or a modified native executable is outside the shared stage format.
