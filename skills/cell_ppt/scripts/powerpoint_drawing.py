"""Live PowerPoint work on a dedicated copy. No slide images or movie playback."""


class Typing:
    """Append real text to a native text frame, preserving its source run styles."""
    def __init__(self, source, box):
        self.box = box
        self.frame = box.TextFrame
        text = source.TextFrame.TextRange
        self.styles = {}
        for i in range(1, text.Runs().Count + 1):
            run = text.Runs(i, 1)
            if run.Length < 1:
                continue
            f = run.Font
            self.styles[int(run.Start)] = (f.Name, f.NameFarEast, f.Size, f.Bold,
                                           f.Italic, f.Underline, f.Color.RGB)
        self.frame.AutoSize = 0
        self.frame.TextRange.Text = ''
        self.offset = 1

    def append(self, char):
        inserted = self.frame.TextRange.InsertAfter(char)
        style = self.styles.get(self.offset)
        if style and char not in '\v\r\n':
            family, east, size, bold, italic, underline, color = style
            f = inserted.Font
            if family:
                f.Name = family
            if east:
                f.NameFarEast = east
            if size > 0:
                f.Size = size
            if bold in (0, -1):
                f.Bold = bold
            if italic in (0, -1):
                f.Italic = italic
            if underline in (0, -1):
                f.Underline = underline
            if color >= 0:
                f.Color.RGB = color
        self.offset += len(char.encode('utf-16-le')) // 2


class Drawing:
    """Temporary native PowerPoint shapes in the editor, never an imitation toolbar."""
    def __init__(self, slide, helpers):
        self.slide = slide
        self.helpers = helpers
        self.window = None
        self.drafts = {}
        self.text = {}
        self.selected = None
        self.created = self.resized = self.typed = self.completed_text = 0
        self.native_lines = 0
        self.unsized = set()
        self.proportional = set()

    def prepare_text(self, sid, shape, clone):
        self.text[sid] = Typing(shape, clone)

    def append(self, sid, char):
        self.text[sid].append(char)
        self.typed += 1

    def verify_text(self, sid, expected):
        actual = self.text[sid].frame.TextRange.Text
        # PowerPoint may normalize a pasted line ending to a paragraph break.
        if actual.replace('\r', '\n') == expected.replace('\r', '\n'):
            self.completed_text += 1

    def begin(self, sid, source, left, top, has_text=False):
        if sid in self.drafts or sid in self.unsized:
            return self.drafts.get(sid)
        # Duplicate the actual vector, chart, group or image. All intermediate
        # sizes are native editor objects. Keep source geometry untouched, since
        # repeated scaling would round anchors or reflow grouped type.
        draft = source.Duplicate().Item(1)
        self.helpers.append(draft)
        try:
            draft.Visible = 0
            if has_text:
                draft.TextFrame.TextRange.Text = ''
            elif int(draft.Type) == 19:  # msoTable
                # A narrow table reflows each cell into a column of letters.
                # Grow only the native grid, then reveal the untouched table.
                table = draft.Table
                columns = range(1, table.Columns.Count + 1)
                for row in range(1, table.Rows.Count + 1):
                    for column in columns:
                        table.Cell(row, column).Shape.TextFrame.TextRange.Text = ''
            # A grouped vector needs only one COM mutation per size when
            # its aspect ratio is fixed. Do not distort nested geometry.
            if int(draft.Type) in (6, 11, 13, 28, 29) and draft.Width>1 and draft.Height>1:
                draft.LockAspectRatio = -1
                draft.Width = max(.75, min(3., float(draft.Width)*.03))
                self.proportional.add(sid)
            else:
                draft.LockAspectRatio = 0
                draft.Width = 1.
                draft.Height = 1.
            draft.Left, draft.Top = left, top
            draft.Visible = -1
        except Exception:
            # Some native controls, linked objects and tables reject resizing.
            # Keep the original in source order and never rasterize a substitute.
            draft.Visible = 0
            self.unsized.add(sid)
            return None
        self.drafts[sid] = draft
        self.created += 1
        return draft

    def grow(self, sid, width, height):
        draft = self.drafts.get(sid)
        if draft is None:
            return
        draft.Width = max(.1, width)
        if sid not in self.proportional:
            draft.Height = max(.1, height)
        self.resized += 1

    def extend_line(self, sid, a, b):
        draft = self.drafts.get(sid)
        if draft is None:
            return
        # Duplicating the connector preserves arrowheads, flip flags and pen.
        draft.Width = max(.01, abs(a[0]-b[0]))
        draft.Height = max(.01, abs(a[1]-b[1]))
        draft.Left = min(a[0], b[0])
        draft.Top = min(a[1], b[1])
        self.native_lines += 1

    def select(self, obj):
        if obj is None or self.window is None:
            return False
        try:
            obj.Visible = -1
            obj.Select()
            self.selected = obj.Id
            return self.owns_selection()
        except Exception:
            self.selected = None
            return False

    def owns_selection(self):
        if self.selected is None or self.window is None:
            return False
        try:
            selected = self.window.Selection.ShapeRange
            return (selected.Count == 1 and selected.Item(1).Id == self.selected
                    and self.window.View.Slide.SlideID == self.slide.SlideID)
        except Exception:
            return False

    def unselect(self):
        if self.owns_selection():
            self.window.Selection.Unselect()
        self.selected = None

    def finish(self, sid):
        draft = self.drafts.pop(sid, None)
        if draft is not None:
            draft.Visible = 0
            draft.Delete()
            self.helpers.remove(draft)

    def report(self):
        return dict(native_drafts=self.created, native_resizes=self.resized,
                    native_line_steps=self.native_lines, native_characters=self.typed,
                    verified_text_boxes=self.completed_text, non_resizable=len(self.unsized))
