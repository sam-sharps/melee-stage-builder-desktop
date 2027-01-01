# Melee Stage Builder

On Home, choose **Open asset pack** and select the `.msbpack` file from your friend. Stage Builder finds your unmodified US 1.02 Melee ISO through Slippi Launcher or asks you to choose it. This setup works offline. Keep your own ISO accessible while the app prepares the stages.

You can also choose **Get assets** to download the ingredients. Both routes check the complete collection against the catalog in the app. Play and stage editing unlock after every asset passes and the local stage installation is ready. To give a friend your pack, choose **Settings → Game files → Show asset pack**, which selects the single file in Explorer or Finder. Your friends supply their own ISO. Your stage edits and settings live in your own player profile.

Get assets runs in the background. You can choose **Browse stages**, open Settings, test the controller, or configure a connection while files download. When setup finishes, you can edit and play from the same library. Choose **View setup progress** on Home to see the current file. Once setup finishes, Home replaces **Get assets** with the play controls. It shows bytes when the transfer size is known. If setup stops, read the issue, use **Next issue** for additional failures, then choose **Retry setup**. The retry reuses files that already passed verification.

On Mac, Metal prepares shaders as it encounters them. Later visits reuse the cache on that Mac. Changes to the graphics engine, driver, or render configuration can require another preparation pass.

## Make a stage

Choose **Stage builder** on Home. The library starts with Rotated Land, Inverse Battlefield, Levels and Ultimate Destination. Choose **New stage** to make a copy of a Melee or mod stage. Pick a name and folder, then choose **Create and edit**. To keep working on an existing stage, double-click it or select it and press **A**.

Drag a piece to move it, a corner to resize it, or the round handle to rotate it. Its exact position, size, material and ledges are in the panel on the right, along with **Reshape** and **Motion**. **Pieces** opens the piece library: search it, then click a piece or drag it onto the stage. Drag across empty space or hold **Shift** to select several pieces. Hold **Alt** while dragging to ignore the grid.

Right-drag to pan and scroll to zoom. **Controls** lists every keyboard, mouse and controller action for what you are doing. Switch input devices at any time.

| Action | Keyboard and mouse | Controller |
| --- | --- | --- |
| Show controls | F3 | Z |
| Add a piece | A | R + A |
| Undo / Redo | Ctrl+Z / Ctrl+Shift+Z | L + B / R + B |
| Save | Ctrl+S | Saves when you play or leave |
| Save and play | F2 | Start |
| Return to editing | F2 | Y + B |
| Choose fighter | F5 | Z + Start |
| Take stage photo | F4 | Z + D-pad down |
| Save and return to the library | Library | L + R + Start |

On a Mac, use ⌘ in place of Ctrl. **Play** in the library starts you in the match. Use the same shortcut to jump back into editing. **Actions** lets you move, duplicate, or rename a stage, or send it to Melee Unlocked.

## Play with friends

Open **Stage select** in the library and add the stages you want, then choose **Use these stages**. You can save a selection and reuse it for a console ISO. **Use default stages** restores the default lineup.

Choose **Play online** to host or join a friend with the same app version and asset pack. After character select, both of you see the same stage picker. **Your stages** and **Friend's stages** contain your saved creations, including edits made directly to a stage. P1 is the host and P2 is the guest. Use **L/R** on a controller or **Q/E** with the default keyboard controls to change folders. Either player can highlight a stage and confirm it. After a match, return to the picker to try the other player's stage. The shared libraries last for that connection. Your local saves stay on your own computer.

Custom stage icons are photos from the game. The automatic view centers on the platforms near the player spawns. Online, a shared stage shows its exact edit photo when your computer has it, or the original stage photo while you browse. To choose your own picture, frame the stage in the local editor and press **F4**, or use **Game → Take Stage Photo**. Taking a photo in the editor saves the current edits and brings you back to them. You can also take a photo during local play. The photo leaves out fighters, the HUD and editor controls. In the stage library, **Actions → Use automatic photo** restores the default for the selected stage. A console export embeds the chosen pictures in the disc’s stage selector.

During online play, the small **Ping** reading shows the round trip to your friend. After a game, choose **F1 → Debug → Match report** to see how often each computer presented a frame late, whether either exceeded its CPU frame budget, and whether ping spiked between you. The report opens on the most recently finished match. You can select an earlier one or choose **Open saved reports** to see the files from previous sessions. Press **Esc** or controller **B** to return to the game.

**F1 → Debug** also has an internet check and a connection overlay, both off until you turn them on. With the check on, each computer measures its own connection in the background. A spike on one side can help narrow down a connection problem. Sometimes the measurements only show a delay somewhere between the two players.

## Play in Melee Unlocked

Your stages also work in Melee Unlocked, and so do your friends' when they have Melee Stage Builder too.

On Windows, leave **Play my stages and my friends' stages in Melee Unlocked** ticked in the installer. To turn it on or off later, choose **Melee Unlocked** at the top of the library and use the **Stage support** switch. It changes two files of the game and keeps the official ones beside them, so off gives you the official game again. Close Melee Unlocked first. Uninstalling Melee Stage Builder turns it off too. After an update of Melee Unlocked, open Melee Stage Builder once and it goes back on.

On a Mac, choose **Open Melee Unlocked** at the top of the library. Your stages do not work when you open the game any other way. After Melee Unlocked updates itself, close it and open it from here again.

Choose **Actions → Send to Melee Unlocked** for a stage, or use the same item in a folder's menu for all of its stages. In Melee Unlocked, pick **Custom stage** on the stage select. The stage goes there with its music.

Online, your friend gets your stage by itself when you pick it. A big stage takes a few seconds. With one opponent, music they lack follows during the match and plays from a later one on. Both of you need **Opponents' stages** on in Melee Unlocked's launcher. Stage support turns it on, unless you have chosen off there yourself.

If Melee Unlocked is newer than the app knows, it says so and changes nothing. A later version of Melee Stage Builder adds support for it.

## Build a console ISO

Open **Console ISO** in the library. Add stages, put them in order, and choose **Build console ISO** to save the disc image. To change a stage, go back to **Stage library**. Your selection stays in place.

## Windows updates

Open **Melee Stage Builder** from the Desktop or Start menu. The installed launcher checks the project's latest GitHub release. It verifies the release signature and the downloaded installer before applying an update. If you are offline, you can still open the installed game. Your ISO, asset pack, controller settings and saved stages carry over. The update log is `%APPDATA%\native-melee-stage-builder\Logs\update.log`.

Players with an older private build need to run the installer from this repository once to use its update feed. See the [Windows updates guide](../releases/windows/UPDATES.md) for repository access and release files.

## Asset downloads

If a download fails, choose **Retry setup**. Verified downloads stay in the player profile between attempts. **Settings → Game files → Import asset folder** accepts matching originals. You can also open a complete asset pack from a friend.

The Mango–Lucky Pride Match music is part of the required collection. **Get assets** uses `yt-dlp` to obtain the Final Fantasy X battle theme and DJ Excellence’s “Beat to Wonderland.” If you need the download tool, the app fetches and verifies a copy for your player profile. An offline pack carries the verified recordings, game music, and archived pages. [Mango–Lucky Pride Match set on YouTube](https://www.youtube.com/watch?v=ZS_wtLB6ywI)

The profile normally lives at `~/Library/Application Support/native-melee-stage-builder` on macOS and `%APPDATA%\\native-melee-stage-builder` on Windows. A portable installation uses the game's `user` folder.
