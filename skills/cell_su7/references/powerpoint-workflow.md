# PowerPoint post-processing

Default on Windows and macOS: `run_cell_ppt_ooxml.py` writes native custom-geometry shapes and editable text boxes in one atomic PPTX save. Reopen the file for verification. This is fast file generation, not live drawing. Existing decks must be supplied as saved input files and written to a new output copy.

Preserve each SVG atom in source back-to-front order. Each paint of a compound atom uses one DrawingML path containing all contours and original winding; never emit one solid shape per contour. The inner contours are holes. Current PPT export accepts nonzero winding and rejects even-odd fills needing preprocessing. Do not conceal unsupported geometry in a raster image.

Only collapse adjacent identical opaque whole atoms, keeping the first. Preserve non-adjacent repetitions and transparency. Non-rendering display/visibility and zero-opacity paint are excluded by the parser. Regenerate old split-contour caches from SVG before using this backend.

Legacy Windows COM (`run_cell_ppt.ps1`) is opt-in for live demonstration of simple single-contour artwork. It rejects compound caches before touching PowerPoint because the old per-subpath API route destroys holes. It is slower for many paths. Never select it automatically for a complex scientific figure merely because PowerPoint is installed.

Verify: no raster media, all expected native text, preserved contour counts, correct source stacking, saved PPTX reopens, and PowerPoint's rendered slide has no accidental opaque covers. Inspect label positions against the original. Existing user artwork must remain intact.

## Native reconstruction playback on Windows

After preparing the editable deck, run `scripts/run_ppt_path_playback.ps1 -InputPptx <prepared.pptx> -OutputPptx <new-unique-name.pptx>`. Choose a mode per replay.

| 展示方式 | 参数 | 画面 |
| --- | --- | --- |
| 快速描摹（默认） | `-Mode Drag` | In PowerPoint Normal view, pointers visit the real ribbon while native shapes grow, connectors extend and text is entered. |
| 细节描摹 | `-Mode Trace` | The arrow starts on the native contour and the partial stroke extends to its tip. The finished graphic replaces the temporary outline. |

In 细节描摹, each pointer is capped at 3 cm/s by default. The player derives the display scale from PowerPoint zoom and Windows monitor dimensions. When physical dimensions are unavailable, it uses the nominal display scale and records that calibration in the playback metrics. Pass `-MaxCursorCmPerSecond 2` for a lower ceiling. Pointers hide during travel between separate contours, and already drawn segments remain visible.

快速描摹 edits the open PowerPoint copy through COM. Resize temporary native duplicates of the original objects and insert characters into native text frames. Replace completed drafts with the original shapes in their original order to preserve geometry and styles. If a control cannot be resized, reveal its original in source order. Keep the thumbnail pane and real ribbon visible. The transparent surface contains pointer cues only.

Use `cursor_ribbon.py` and `powerpoint_controls.ps1` to locate actual Home controls in the foreground PowerPoint window and open its owned dropdowns. Supported visits include Shapes, Shape Fill, Arrange, Font and Font Size. Availability depends on the ribbon layout, language and selection. Only a matching size or white background swatch on a verified selected draft can be applied through the dropdown. Other visits inspect the gallery and return to the slide. Skip missing controls. Never synthesize a menu, move the system pointer or send global keystrokes. A recorded menu visit shows that a real dropdown opened. It does not imply every command was clicked.

When recording is requested, capture the live editor, including the ribbon, owned popups, slide thumbnail and moving pointers. Exclude unrelated windows and account details. Verify the actual popup, moving pointer, trail and changes on the slide in sample frames. If there are no recorded visits, do not claim a menu was shown. Capture independently of the drawing loop. The drawing target is 60 frames per second. Actual frame rate depends on the host and recorder.

Both modes split the source path/object sequence into 12 contiguous slices. Each pointer progresses independently in source order and disappears when its slice finishes. Text appears character by character. Separate contours keep their own starts and strokes in 细节描摹. Objects without a supported contour are revealed in source order. Only three lead pointers carry labels. Tapered trails follow the actual motion between display frames. Trails and click rings disappear with the pointer. Clear the trail at contour breaks. Quick tracing requires an owned, non-activating, click-through pointer surface. Only Detailed tracing retains the temporary PowerPoint shape fallback. Remove all helpers before saving.

The player opens a unique working copy, maximizes the editor and requests focus once. Quick tracing uses Normal view (`ppViewNormal`) with the ribbon expanded. Before the first frame, limit the thumbnail pane to 8% of the editor width if it is wider and adjustable. This brings the slide closer to the left. Set the zoom to 96% of the fitted value to leave space for native selection handles. Leave the notes divider and all object positions unchanged. Detailed tracing keeps its separate slide editing view. Fit the slide after layout, then freeze the scale. `-Windowed` skips maximization. `-Mode Visibility` selects simple visibility playback. Open the finished PPTX for editing. For live drawing, rerun the player on a new copy. F5 plays a slide show and cannot demonstrate edits in the editor.

If `ELEMENT_PLAYBACK_WAITING_FOR_FOREGROUND` appears, use the computer-use skill to locate and activate the exact preview window. Read `<output-directory>/window-ready.json` for the copy path, run ID and HWND; select the corresponding window from the desktop inventory. Do not activate an unrelated user deck. A later user window switch pauses playback. When this preview returns to the foreground, rebind the cursor layer to the current slide bounds. Preserve the existing zoom and scroll position.

For a setup or recording that must be checked before the first frame, add `-WaitForStart`. Once `ELEMENT_PLAYBACK_WAITING_FOR_START` appears, inspect and foreground the full-screen blank canvas, then create the exact `start_file` named in `window-ready.json`. Its name includes the run ID, so an old start signal cannot release a new run. This optional gate times out after 15 minutes; `playback.cancel` in the output directory stops the run. After release, preserve the prepared view. Never move or zoom the canvas to follow pointers. Use a fresh output directory when using cancellation or the legacy recording gate.

For "replay" or "demonstrate again", rerun from the complete prepared native deck into another new copy with a unique basename. Reusing the completed output as a live blank canvas or opening multiple copies with the same title can hide the wrong document or make window selection ambiguous. Keep all existing user artwork and source files intact. Wait for `PATH_PLAYBACK_OK`, verify the final native objects/text and absence of preview helpers, and keep the measured time in the internal report. Follow the numbered progress rule in SKILL.md. Share timing only on request. Example timings from one diagram do not establish a fixed playback duration. This helper has no macOS desktop implementation.
