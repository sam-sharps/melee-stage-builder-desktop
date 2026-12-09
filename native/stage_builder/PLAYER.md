# Melee Stage Builder

On Home, choose **Open asset pack** and select the `.msbpack` file from your friend. Stage Builder finds your unmodified US 1.02 Melee ISO through Slippi Launcher or asks you to choose it. This setup works offline. Keep your own ISO accessible while the app prepares the stages.

You can also choose **Get assets** to download the ingredients. Both routes check the same 966 assets against the catalog in the app. Play and stage editing unlock after every asset passes and the local stage installation is ready. Choose **Show asset pack** to select the single shareable file in Explorer or Finder. Your friends supply their own ISO. Your stage edits and settings live in your own player profile.

Get assets runs in the background. You can browse stages under **Stage packs & console ISO**, open Settings, test the controller, or configure a connection while files download. The open library switches to pack management once setup finishes. Choose **View setup progress** on Home to see the current file. Once setup finishes, Home replaces **Get assets** with the play controls and **Show asset pack**. It shows bytes when the transfer size is known. If setup stops, read the issue, use **Next issue** for additional failures, then choose **Retry setup**. The retry reuses files that already passed verification.

On Mac, Metal prepares shaders as it encounters them. Later visits reuse the cache on that Mac. Changes to the graphics engine, driver, or render configuration can require another preparation pass.

Choose **Stage builder** on Home to edit inside the game. It opens the last editable stage you selected, or an editable stage from the installed pack. Drag with the mouse to move a piece. Press **F2** to save and play with your changes, then press **F2** to edit again. You can also use **Game → Switch Edit / Play** or the Mac window toolbar. Choose **Game → Save and Change Test Fighter** (F5 or Z+Start on a controller) to save your edits, pick a character, and return to the same stage. Press **F3** or choose **Game → Stage Controls** for the current tool’s controls. The Build page shows your assigned keys for adding and duplicating pieces. Undo with **Command+Z** on Mac or **Ctrl+Z** on Windows. Redo with **Command+Shift+Z** on Mac, or **Ctrl+Y** or **Ctrl+Shift+Z** on Windows. On a controller, **Start** saves and plays and **Y+B** returns to editing in the local builder.

**Choose stage** opens the in-game stage selector. Highlight a stage and press **A** to edit. Protected templates offer a copy in stage options. The next time you choose Stage builder, it reopens your last editable stage.

Choose **Play online** to host or join a friend with the same app version and asset pack. After character select, both of you see the same stage picker. **Your stages** and **Friend's stages** contain your saved creations, including edits made directly to a stage. P1 is the host and P2 is the guest. Use **L/R** on a controller or **Q/E** with the default keyboard controls to change folders. Either player can highlight a stage and confirm it. After a match, return to the picker to try the other player's stage. The shared libraries last for that connection. Your local saves stay on your own computer.

Custom stage icons are photos from the game. The automatic view centers on the platforms near the player spawns. Online, a shared stage shows its exact edit photo when your computer has it, or the original stage photo while you browse. To choose your own picture, frame the stage in the local editor and press **F4**, or use **Game → Take Stage Photo**. Taking a photo in the editor saves and applies the current edits. You can also take a photo during local play. The photo leaves out fighters, the HUD and editor controls. In the desktop Pack library, **Use automatic photo** restores the default for the selected stage. A console export embeds the chosen pictures in the disc’s stage selector.

During online play, the small **Ping** reading shows the round trip to your friend. After a game, choose **Diagnostics → Match report** or **F1 → Match report** to see how often each computer presented a frame late, whether either exceeded its CPU frame budget, and whether ping spiked between you. The report opens on the most recently finished match. You can select an earlier one or choose **Open saved reports** to see the files from previous sessions. Press **Esc** or controller **B** to return to the game.

Each computer can also make its own background internet check. A spike on one side can help narrow down a connection problem. Sometimes the measurements only show a delay somewhere between the two players. You can turn the internet check and optional live counters on or off in **Diagnostics**.

**Stage packs & console ISO** on Home opens the pack library inside the same window. Open a stage and choose **Test stage** to play your edit. Press **F2** or choose **Game → Return to Stage Editor** to resume at the same selection and zoom. Choose **Home** in the library to return to the launcher. To put an in-game edit on console, choose **Add stage → In-game saves**, pick the saved stage, then **Export console ISO → Save console ISO**. The export uses the stages selected in that pack.

## Windows updates

Open **Melee Stage Builder** from the Desktop or Start menu. The installed launcher checks the project's latest GitHub release. It verifies the release signature and the downloaded installer before applying an update. If you are offline, you can still open the installed game. Your ISO, asset pack, controller settings and saved stages carry over. The update log is `%APPDATA%\native-melee-stage-builder\Logs\update.log`.

Players with an older private build need to run the installer from this repository once to use its update feed. See the [Windows updates guide](../releases/windows/UPDATES.md) for repository access and release files.

## Asset downloads

If a download fails, choose **Retry setup**. Verified downloads stay in the player profile between attempts. **Settings → Advanced → Import asset folder** accepts matching originals. You can also open a complete asset pack from a friend.

The Mango–Lucky Pride Match music is part of the required collection. **Get assets** uses `yt-dlp` to obtain the Final Fantasy X battle theme and DJ Excellence’s “Beat to Wonderland.” If you need the download tool, the app fetches and verifies a copy for your player profile. An offline pack carries the verified recordings, game music, and archived pages. [Mango–Lucky Pride Match set on YouTube](https://www.youtube.com/watch?v=ZS_wtLB6ywI)

The profile normally lives at `~/Library/Application Support/native-melee-stage-builder` on macOS and `%APPDATA%\\native-melee-stage-builder` on Windows. A portable installation uses the game's `user` folder.
