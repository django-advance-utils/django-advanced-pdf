import copy

from reportlab import rl_config
from reportlab.lib.rl_accel import fp_str
from reportlab.lib.utils import annotateException, flatten
from reportlab.platypus.flowables import Flowable
from reportlab.platypus.flowables import PageBreak
from reportlab.platypus.para import handleSpecialCharacters
from reportlab.platypus.paragraph import Paragraph
# noinspection PyProtectedMember
from reportlab.platypus.tables import Table, _calc_pc, spanFixDim, CellStyle
from six import string_types

from django_advanced_pdf.engine.enhanced_table.data_paragraph import DataParagraph
from django_advanced_pdf.engine.utils import DecimalText

OVERFLOW_ROW = -9999
HEADER_FOOTER = 7777
UNDEFINED_ROW = -8888

KEEP_TYPE_NA = 0
KEEP_TYPE_SPAN = 1
KEEP_TYPE_START = 2
KEEP_TYPE_MIDDLE = 3
KEEP_TYPE_END = 4
KEEP_TYPE_BREAK = 5


# noinspection PyPep8Naming
class EnhancedTable(Table):
    """
    An enhanced version of Reportlab's Table class.
    Key differences are the ability to supply details for continuation header/footer which get used when a
    table splits across page boundaries.
    Data rows can be supplied with corresponding properties which indicate if a particular row is a header, total data
    or blank row. This information is used to help fine-tune where a table can be split should the need arise.
    """

    def __init__(self, table_data, headers=None, footers=None, min_rows_after_header=1, min_rows_before_total=1,
                 col_widths=None, row_heights=None, style=None,
                 repeat_rows=0, repeat_cols=0, split_by_row=1, empty_table_action=None, ident=None,
                 h_align=None, v_align=None, normalized_data=0, cell_styles=None,
                 _calc_row_splits=True, initial=False, pos_x=None, pos_y=None, colpositions=None,
                 keep_header_rows=None, check_break=True):
        """
        Class Constructor.

        Custom parameters
        =================
        @type   table_data : dict
        @param  table_data : dictionary of row data (key='row_data'), variables ('variables') and
                             properties ('properties') for each row of this table (keys are 'row_data', 'variables'
                             and 'properties' respectively). Each contains a list of data, one entry per row.
                             Variables contains the substitution values for continuation headers and footers.
                             Properties are used primarily to indicate whether a row is a header, total, data or blank.
        @type   headers : list
        @param  headers : list of row data and styles for a continuation header, if required
        @type   footers : list
        @param  footers : list of row row data and styles for a continuation footer, if required
        @type   min_rows_after_header : int
        @param  min_rows_after_header : The number of rows to mark as non-splittable after any row marked with a
                                        property of 'HEADER'
        @type   min_rows_before_total : int
        @param  min_rows_before_total : The number of rows to mark as non-splittable immediately prior to any row
                                        marked with a property of 'TOTAL'
        @type   _calc_row_splits      : bool
        @param  _calc_row_splits      : private parameter used to control the calculation of nosplit commands

        Parameters inherited from Reportlab's reportlab.platypus.tables.Table class
        =================
        @type   col_widths : list
        @param  col_widths : a list of column widths as expected by ReportLab Table
        @type   row_heights : list
        @param  row_heights : a list of row heights as expected by ReportLab Table
        @type   style : list
        @param  style : a list of row styles (commands) as expected by ReportLab Table
        @type   repeat_rows : int
        @param  repeat_rows : The number of initial rows to repeat on subsequent pages if a table is split vertically
        @type   repeat_cols : int
        @param  repeat_cols : NOT SUPPORTED (ReportLab functionailty)
        @type   h_align     : str
        @param  h_align     : horizontal alignment as expected by ReportLab Table
        @type   v_align     : str
        @param  v_align     : vertical alignment as expected by ReportLab Table
        @type   normalized_data     : int
        @param  normalized_data     : Flag to indictae whether teh table data passed in is already normalised or not
        @type   cell_styles : list
        @param  style : a list of cell styles (commands) as expected by ReportLab Table
        @rtype  : EnhancedTable
        @return : An Enhanced Table object, based on ReportLab Table
        """
        self._height = 0
        self.availWidth = 0
        self.initial = initial
        self.headers = headers
        self.footers = footers
        self.data = table_data.get('row_data', [])
        self.variables = table_data.get('row_variables', [{} for _ in range(len(self.data))])
        self.properties = table_data.get('row_properties', [{} for _ in range(len(self.data))])
        self.keep_with_next = table_data.get('keep_with_next', [KEEP_TYPE_NA for _ in range(len(self.data))])
        self.headers_index = table_data.get('headers_index', [False for _ in range(len(self.data))])
        self.footers_index = table_data.get('footers_index', [False for _ in range(len(self.data))])
        self.min_rows_after_header = min_rows_after_header
        self.min_rows_before_total = min_rows_before_total
        self.pos_x = pos_x
        self.pos_y = pos_y
        self._colpositions = colpositions
        self.keep_header_rows = keep_header_rows
        # Set on a remainder that starts with a kept header put back by the split that made it, and
        # how many rows it starts with that are not data: repeated rows, header and kept header
        self._kept_header_inserted = False
        self._leading_rows = 0
        # Set by sections.scale_text: a row may have outgrown the page (_split_tall_row)
        self.split_tall_rows = False
        self.check_break = check_break
        no_split_cmds = self._calc_nosplit_positions(_calc_row_splits)

        if no_split_cmds:
            if style:
                style += no_split_cmds
            else:
                style = no_split_cmds

        Table.__init__(self,
                       data=self.data,
                       colWidths=col_widths,
                       rowHeights=row_heights,
                       style=style,
                       repeatRows=repeat_rows,
                       repeatCols=repeat_cols,
                       splitByRow=split_by_row,
                       emptyTableAction=empty_table_action,
                       ident=ident,
                       hAlign=h_align,
                       vAlign=v_align,
                       normalizedData=normalized_data,
                       cellStyles=cell_styles)

    def _getFirstPossibleSplitRowPosition(self, availHeight, ignoreSpans=0):
        # Note - this is actually looking for the BEST available split position, which is not necessarily the first.
        impossible = {}
        if self._spanCmds:
            self._getRowImpossible(impossible, self._rowSpanCells, self._spanRanges)
        if self._nosplitCmds:
            self._getRowImpossible(impossible, self._rowNoSplitCells, self._nosplitRanges)

        h = 0
        n = 1

        header_index = None
        footer_index = None

        split_at = 0  # from this point of view 0 is the first position where the table may *always* be split
        # forced_split tracks the largest position whose rows physically fit in availHeight,
        # ignoring keep-with-next/span constraints. _splitRows takes it where the constrained
        # split_at would not shrink the table, or where no split_at exists and refusing cannot
        # help (the last resort).
        forced_split = 0
        use_middle = True
        for i, (rh, header_index, footer_index, keep_with_next) in enumerate(zip(self._rowHeights,
                                                                                 self.headers_index,
                                                                                 self.footers_index,
                                                                                 self.keep_with_next)):

            number_of_header = 0
            if header_index is not None:
                number_of_header = self.headers[header_index].row_length

            footer_height = 0
            if footer_index is not None:
                footer_height = self.footers[footer_index].rows_height

            if h + rh > availHeight - footer_height:
                break
            # rows[0:n] fit within the available height at this point
            forced_split = n
            if keep_with_next == KEEP_TYPE_BREAK:
                split_at = n
                break

            if (self.initial or i > number_of_header) and n not in impossible and\
                    keep_with_next in [KEEP_TYPE_NA, KEEP_TYPE_END, KEEP_TYPE_MIDDLE]:

                if keep_with_next in [KEEP_TYPE_NA, KEEP_TYPE_END]:
                    use_middle = False
                    split_at = n
                elif use_middle:
                    split_at = n
            h = h + rh
            n += 1

        return split_at, header_index, footer_index, forced_split

    @staticmethod
    def merge_variables_into_data(data, variables):
        """
        This takes a list of table data and combines it with its associated variables (if supplied)
        This allows us to substitute variables into rows to create header/footer rows for use when splitting tables.
        """

        output = []
        for row in data:
            row_data = []
            for col in row:
                if isinstance(col, DataParagraph):
                    row_data.append(col.merge_variables(variables))
                elif isinstance(col, Paragraph):
                    row_data.append(col)
                    # row_data.append(col.merge_variables(variables))
                elif isinstance(col, DecimalText):
                    row_data.append(col.merge_variables(variables))
                else:
                    if col != '':
                        try:
                            value = ""
                            col = col.decode('utf-8')
                            col = handleSpecialCharacters(None, col)
                            col = ''.join(col).encode('utf-8', 'ignore')
                            for c in col:
                                value += c
                            col = value
                        except Exception:
                            pass
                    if col and variables:
                        try:
                            row_data.append(col % variables)
                        except TypeError:
                            # This is a Decimal Text, text needs to be removed, updated and reinserted
                            text = col.m_text
                            updated_text = text % variables
                            col.m_text = updated_text
                            row_data.append(col)
                    else:
                        row_data.append(col)
            output.append(row_data)

        return output

    def _cr_1_1_enhanced(self, n, repeat_rows, header_rows, cmds):
        # Modified version of Table._cr_1_1
        for c in cmds:
            c = tuple(c)
            (sc, sr), (ec, er) = c[1:3]
            if sr in ('splitfirst', 'splitlast'):
                self._addCommand(c)
            else:
                # if sr >= 0 and sr >= repeat_rows and sr < n and er >= 0 and er < n:
                if 0 <= sr < n and sr >= repeat_rows and 0 <= er < n:
                    # Ignore commands which are before the split_point (n) and start after repeat_rows
                    continue
                if repeat_rows <= sr < n:
                    sr = repeat_rows + header_rows
                elif sr >= repeat_rows and sr >= n:
                    sr = sr + repeat_rows + header_rows - n
                if repeat_rows <= er < n:
                    er = repeat_rows + header_rows
                elif er >= repeat_rows and er >= n:
                    er = er + repeat_rows + header_rows - n
                self._addCommand((c[0],) + ((sc, sr), (ec, er)) + c[3:])

    def _add_offset_commands(self, n, cmds):
        for c in cmds:
            c = tuple(c)
            (sc, sr), (ec, er) = c[1:3]
            sr += n
            er += n
            self._addCommand((c[0],) + ((sc, sr), (ec, er)) + c[3:])

    def _moving_on_cannot_help(self, availHeight, doInRowSplit):
        """
        True when this table is at the top of a frame and no frame it could move on to would let
        it fit or split: even in the tallest, the table does not fit whole and gives no split
        position past the repeated rows. Moving it on would then only leave this frame empty before
        forcing the split anyway. Part way down a frame, the table is left to move on: it is often
        the rest of a split that just ended above it, and forcing it there would repeat that
        split's kept header straight under itself. ReportLab sets ``_frame`` and ``canv`` on a
        flowable while splitting it, and ``canv._doctemplate`` while building; without them, assume
        moving on may help.
        """
        frame = getattr(self, '_frame', None)
        doc = getattr(getattr(self, 'canv', None), '_doctemplate', None)
        if frame is None or doc is None or not frame._atTop:
            return False
        # With every column a fixed width (as from XML) the row heights are the same in any frame.
        # Otherwise a wider frame may wrap rows shorter, and these heights say nothing about it.
        fixed_widths = all(isinstance(width, (int, float)) for width in self._argW)
        width = frame._width - frame._leftPadding - frame._rightPadding
        # The current page's template, and those of the pages to come. A doc can say which those
        # are (DocTemplate's first page template never recurs); otherwise assume any of them.
        following = getattr(doc, 'following_page_templates', None)
        templates = [doc.pageTemplate] + (following() if following else doc.pageTemplates)
        tallest = availHeight
        for template in templates:
            for other in template.frames:
                other_width = other._width - other._leftPadding - other._rightPadding
                if not fixed_widths and other_width > width + rl_config._FUZZ:
                    return False
                tallest = max(tallest, other._height - other._topPadding - other._bottomPadding)
        if tallest <= availHeight + rl_config._FUZZ:
            return True
        height = 0
        for row_height in self._rowHeights:
            if row_height < 0:
                # OVERFLOW_ROW / UNDEFINED_ROW: ReportLab's long table optimisation stopped working
                # out heights here, so nothing can be said about the taller frame
                return False
            height += row_height
            if height > tallest + rl_config._FUZZ:
                break
        else:
            return False  # it fits whole there
        n = self._getFirstPossibleSplitRowPosition(tallest, ignoreSpans=doInRowSplit)[0]
        return n <= self.repeatRows

    def _first_split_places_data(self, n, availHeight, doInRowSplit):
        """
        True when splitting the first table after its first n rows makes progress though the guard
        below counts it as none. The guard counts the header the rest will repeat as rows carried
        over, but the first table never held that header: the rest gains it as new rows, and every
        row placed past the repeated ones is data. So a first table whose rows are each tall enough
        to fill a page with the next one can be split after one of them, as it can without a
        header. The rest is not the first table, so its own splits must still place a row of data.
        Only where refusing cannot help, as for the last resort: at the top of a frame no frame to
        come would improve on, or after ReportLab has already moved the table on. Part way down a
        page the table still moves on whole, as it always did.
        """
        return (self.initial and not self._kept_header_inserted and self.repeatRows < n and
                (getattr(self, '_postponed', False) or self._moving_on_cannot_help(availHeight, doInRowSplit)))

    def _split_tall_row(self, availHeight, doInRowSplit):
        """
        The last resort before ReportLab's "too large" error: a row taller than any page is made into two, its
        paragraphs split where this page ends and the rest of them carried on in a new row below. Pictures and
        anything else that can't split stay in the first. Returns True when the row was split, with the table's
        rows, styles and commands updated to match, so the table can then be split between the two.

        Only for a table whose text a section has resized (``split_tall_rows``): its long cells were cut to fit a page
        as they were read, at the template's size. Only where moving the table on cannot help, and only for the first row that does not fit.
        """
        if not self.split_tall_rows:
            return False
        if not (getattr(self, '_postponed', False) or self._moving_on_cannot_help(availHeight, doInRowSplit)):
            return False
        used = 0
        for row, height in enumerate(self._rowHeights):
            footer_index = self.footers_index[row]
            room = availHeight - used - (self.footers[footer_index].rows_height if footer_index is not None else 0)
            if height > room:
                break
            used += height
        else:
            return False
        fixed_height = self._argH[row]  # None, or negative (OVERFLOW_ROW), where the row is as tall as its content
        if row < self.repeatRows or (fixed_height is not None and fixed_height >= 0):
            return False

        top, rest, split = [], [], False
        for col, (value, style) in enumerate(zip(self._cellvalues[row], self._cellStyles[row])):
            parts = list(value) if isinstance(value, (list, tuple)) else [value]
            if len(parts) != 1 or not isinstance(parts[0], Paragraph):
                if isinstance(value, string_types) or value is None or \
                        self._cell_height(parts, col, row, style) <= room:
                    top.append(value)
                    rest.append('')
                    continue
                return False  # too tall, and not text
            width = self._cell_width(col, row) - style.leftPadding - style.rightPadding
            space = room - style.topPadding - style.bottomPadding - rl_config._FUZZ
            canv = getattr(self, 'canv', None)
            if parts[0].wrapOn(canv, width, space)[1] <= space:
                top.append(value)
                rest.append('')
                continue
            pieces = parts[0].splitOn(canv, width, space)
            if len(pieces) != 2:
                return False
            top.append((pieces[0],))
            rest.append((pieces[1],))
            split = True
        if not split:
            return False
        self._insert_row_after(row, top, rest)
        return True

    def _cell_width(self, col, row):
        span = (self._spanRanges.get((col, row)) if self._spanCmds else None) or (col, row, col, row)
        return sum(self._colWidths[span[0]:span[2] + 1])

    def _cell_height(self, parts, col, row, style):
        canv = getattr(self, 'canv', None)
        height = sum(part.wrapOn(canv, self._cell_width(col, row), 0xfffffff)[1] for part in parts
                     if hasattr(part, 'wrapOn'))
        return height + style.topPadding + style.bottomPadding

    def _insert_row_after(self, row, top, rest):
        """Row ``row`` becomes two: ``top`` in its place and ``rest`` below it, styled as it was."""
        count = len(self._cellvalues)

        def after(rows, value):
            rows = list(rows)
            return rows[:row + 1] + [value] + rows[row + 1:]

        def moved(command):
            """The command for the rows as they are now: one, or two where it must not run across the split."""
            name, (sc, sr), (ec, er) = command[:3]
            if isinstance(sr, string_types) or isinstance(er, string_types):
                return [command]
            sr, er = sorted((sr + count if sr < 0 else sr, er + count if er < 0 else er))
            if not sr <= row <= er:
                by = 1 if sr > row else 0
                ranges = [(sr + by, er + by)]
            elif name == 'LINEBELOW':  # no line between the halves
                ranges = [(sr, row - 1), (row + 1, er + 1)]
            elif name == 'LINEABOVE':
                ranges = [(sr, row), (row + 2, er + 1)]
            elif name == 'NOSPLIT' or (name == 'SPAN' and sr == row):
                ranges = [(sr, row), (row + 1, er + 1)]
            else:
                ranges = [(sr, er + 1)]
            return [(name, (sc, first), (ec, last)) + tuple(command[3:]) for first, last in ranges if first <= last]

        self._cellvalues = after(self._cellvalues, rest)
        self._cellvalues[row] = top
        self._cellStyles = after(self._cellStyles, [copy.copy(style) for style in self._cellStyles[row]])
        self._argH = after(self._argH, self._argH[row])
        for name in ('variables', 'properties', 'headers_index', 'footers_index'):
            values = getattr(self, name)
            setattr(self, name, after(values, values[row]))
        self.keep_with_next = after(self.keep_with_next, self.keep_with_next[row])
        self.keep_with_next[row] = KEEP_TYPE_NA
        if self.keep_header_rows:
            # It can stop short of the last rows, and the split counts back from its end to find the kept header
            kept = list(self.keep_header_rows)
            self.keep_header_rows = after(kept + [None] * (count - len(kept)), None)
        for name in ('_linecmds', '_bkgrndcmds', '_spanCmds', '_nosplitCmds'):
            setattr(self, name, [new for command in getattr(self, name) for new in moved(command)])
        self._nrows = count + 1
        self._rowHeights = self._argH
        self._calc(self.availWidth or sum(self._colWidths), 0xfffffff)

    # noinspection DuplicatedCode
    def _splitRows(self, availHeight, doInRowSplit=0):

        n, header_index, footer_index, forced_split = self._getFirstPossibleSplitRowPosition(
            availHeight, ignoreSpans=doInRowSplit)
        lim = len(self._rowHeights)
        if n <= self.repeatRows:
            # Last resort: take the largest position that physically fits, where refusing
            # cannot help. That is either
            # - a table ReportLab has already moved to a fresh frame once (``_postponed``,
            #   private to ReportLab: doctemplate.handle_flowable sets it, and raises LayoutError
            #   "too large" if the table still won't split), or
            # - a table at the top of a frame where no frame to come would let it fit or split
            #   either (_moving_on_cannot_help), so moving on would only leave this one empty.
            # The usual case: a continuation table (not ``initial``) with no repeating header
            # may not split after its first row, so it needs its first two rows to fit
            # together; when each fits a page but no two do, nothing else can place it.
            # Elsewhere, refusing lets ReportLab try the next frame, where the table may fit
            # better. Forcing a split may cut through a row span (as the no-progress guard
            # below can), which beats raising.
            if ((getattr(self, '_postponed', False) or self._moving_on_cannot_help(availHeight, doInRowSplit))
                    and self.repeatRows < forced_split < lim):
                n = forced_split
            elif self._split_tall_row(availHeight, doInRowSplit):
                return self._splitRows(availHeight, doInRowSplit)
            else:
                return []
        if n == lim:  # No splitting required
            return [self]

        # No-progress guard.
        # When the table is split, the remainder (r1) re-adds the repeated rows and the
        # repeating header (header_rows rows). It therefore contains
        # (lim - n) + repeatRows + header_rows rows. If the constrained split position n
        # only carves off those repeated rows (i.e. n <= repeatRows + header_rows) then r1
        # ends up at least as large as this table, ReportLab tries to split it again, gets
        # an identical remainder, and loops forever. This happens when a keep-together/span
        # group (e.g. an image cell spanning rows) is taller than the page and so can never
        # land on a page alongside the repeated header.
        # In that case fall back to forced_split - the largest position that physically fits -
        # which guarantees r1 strictly shrinks (even though it may break the span group).
        # A remainder that starts with a put-back kept header knows how many of its rows lead the
        # data (repeated rows, its header, the kept header), even when the header to come is a
        # different length; placing no more than those is no progress.
        header_rows = self.headers[header_index].row_length if header_index is not None else 0
        leading_rows = self._leading_rows if self._kept_header_inserted else self.repeatRows + header_rows
        if n <= leading_rows:
            if self.repeatRows < forced_split < lim and forced_split > n:
                n = forced_split
            elif not self._first_split_places_data(n, availHeight, doInRowSplit):
                # Even the single following row cannot be made to fit. Refuse the split and
                # let ReportLab postpone the table / raise a clear "too large" error rather
                # than spinning. Returning [] avoids an infinite loop.
                if self._split_tall_row(availHeight, doInRowSplit):
                    return self._splitRows(availHeight, doInRowSplit)
                return []

        r0_end = n

        # Check to see if the row we are splitting on is of type 'BLANK'.
        # If it is then we can actually ignore it - i.e. end the first split section (RO) one row earlier.
        # This will probably have adverse side effects if the row had commands associated with it

        # Not for the first row: a forced split after a blank first row would otherwise leave r0
        # with no rows at all, which ReportLab refuses to build.
        insert_pagebreak = False
        try:
            if n > 1 and self.properties[n - 1]['row_type'].upper() == 'BLANK':
                insert_pagebreak = True  # Otherwise reportlab can squeeze in more stuff afterwards, which is bad
                r0_end = n - 1
        except KeyError:  # row_type not specified
            pass

        repeat_rows = self.repeatRows
        repeat_cols = self.repeatCols
        split_by_row = self.splitByRow
        data = self._cellvalues

        # we're going to split into two superRows
        ident = self.ident

        footer_row_data = []
        footer_row_heights = []
        footer_cell_styles = []
        footer_row_variables = []
        footer_row_properties = []
        footer_keep_with_next = []
        footer_commands = []

        if footer_index is not None:
            insert_pagebreak = True
            footer_data = self.footers[footer_index]
            try:
                footer_row_data = self.merge_variables_into_data(footer_data.row_data, self.variables[r0_end - 1])
            except (IndexError, KeyError):
                footer_row_data = footer_data.row_data

            footer_row_heights = footer_data.row_heights
            footer_row_variables = [{} for _ in footer_row_data]
            footer_keep_with_next = [0 for _ in footer_row_data]
            footer_row_properties = [{'row_type': 'HEADING', 'SPLITTABLE': False} for _ in footer_row_data]
            footer_row_data = self.normalizeData(footer_row_data)
            footer_commands = footer_data.commands
            for i in range(footer_data.row_length):
                ncols = len(footer_row_data[i])
                cellcols = []
                for j in range(ncols):
                    cellcols.append(CellStyle('header_footer'))
                footer_cell_styles.append(cellcols)

        r0_table_data = {
            'row_data': data[:r0_end] + footer_row_data,
            'row_variables': self.variables[:r0_end] + footer_row_variables,
            'row_properties': self.properties[:r0_end] + footer_row_properties,
            'keep_with_next': self.keep_with_next[:r0_end] + footer_keep_with_next,
        }

        r0 = EnhancedTable(r0_table_data,
                           col_widths=self._colWidths,
                           row_heights=self._argH[:r0_end] + footer_row_heights,
                           cell_styles=self._cellStyles[:r0_end] + footer_cell_styles,
                           repeat_rows=repeat_rows, repeat_cols=repeat_cols,
                           split_by_row=split_by_row, normalized_data=1,
                           ident=ident,
                           min_rows_after_header=self.min_rows_after_header,
                           min_rows_before_total=self.min_rows_before_total,
                           _calc_row_splits=False,
                           check_break=False,
                           colpositions=self._colpositions)

        # copy the commands

        A = []
        # hack up the line commands
        for op, (sc, sr), (ec, er), weight, color, cap, dash, join, count, space in self._linecmds:

            if isinstance(sr, string_types) and sr.startswith('split'):
                A.append((op, (sc, sr), (ec, sr), weight, color, cap, dash, join, count, space))
                if sr == 'splitlast':
                    sr = er = n - 1
                elif sr == 'splitfirst':
                    sr = n
                    er = n

            if sc < 0:
                sc = sc + self._ncols
            if ec < 0:
                ec = ec + self._ncols
            if sr < 0:
                sr = sr + self._nrows
            if er < 0:
                er = er + self._nrows

            if op in ('BOX', 'OUTLINE', 'GRID'):
                if sr < n <= er:
                    # we have to split the BOX
                    A.append(('LINEABOVE', (sc, sr), (ec, sr), weight, color, cap, dash, join, count, space))
                    A.append(('LINEBEFORE', (sc, sr), (sc, er), weight, color, cap, dash, join, count, space))
                    A.append(('LINEAFTER', (ec, sr), (ec, er), weight, color, cap, dash, join, count, space))
                    A.append(('LINEBELOW', (sc, er), (ec, er), weight, color, cap, dash, join, count, space))
                    if op == 'GRID':
                        A.append(('LINEBELOW', (sc, n - 1), (ec, n - 1), weight, color, cap, dash, join, count, space))
                        A.append(('LINEABOVE', (sc, n), (ec, n), weight, color, cap, dash, join, count, space))
                        A.append(('INNERGRID', (sc, sr), (ec, er), weight, color, cap, dash, join, count, space))
                else:
                    A.append((op, (sc, sr), (ec, er), weight, color, cap, dash, join, count, space))
            elif op in ('INNERGRID', 'LINEABOVE'):
                if sr < n <= er:
                    A.append(('LINEBELOW', (sc, n - 1), (ec, n - 1), weight, color, cap, dash, join, count, space))
                    A.append(('LINEABOVE', (sc, n), (ec, n), weight, color, cap, dash, join, count, space))
                A.append((op, (sc, sr), (ec, er), weight, color, cap, dash, join, count, space))
            elif op == 'LINEBELOW':
                if sr < n and er >= (n - 1):
                    A.append(('LINEABOVE', (sc, n), (ec, n), weight, color, cap, dash, join, count, space))
                A.append((op, (sc, sr), (ec, er), weight, color))
            elif op == 'LINEABOVE':
                if sr <= n <= er:
                    A.append(('LINEBELOW', (sc, n - 1), (ec, n - 1), weight, color, cap, dash, join, count, space))
                A.append((op, (sc, sr), (ec, er), weight, color, cap, dash, join, count, space))
            else:
                A.append((op, (sc, sr), (ec, er), weight, color, cap, dash, join, count, space))

        # The following add back all the row commands (munged above) for the first n rows

        r0._cr_0(n, A, self._nrows, doInRowSplit)

        r0._cr_0(n, self._bkgrndcmds, self._nrows, doInRowSplit)
        r0._cr_0(n, self._spanCmds, self._nrows, doInRowSplit)
        r0._cr_0(n, self._nosplitCmds, self._nrows, doInRowSplit)
        # r0._cr_0_footer(n, footer_commands)
        r0._cr_1_0(HEADER_FOOTER-n, footer_commands, doInRowSplit)

        # Defer-to-next-page guard.
        # The split position above is chosen from the sum of the pre-calculated per-row
        # heights, but ReportLab places r0 by re-wrapping it on its own. When a keep group
        # or row-spanning cell (e.g. an item's image + long description) sits at the front
        # of the remaining data, that re-wrap can come out taller than the height left on a
        # partly-filled page. ReportLab then fails to add r0 and raises
        # "Splitting error(n==N)". If r0 does not fit the height left here but would fit on
        # a fresh full-height frame, refuse the split (return []) so ReportLab postpones the
        # whole table and re-splits it at the top of the next frame, where the group has a
        # full page to land on. A group taller than a full page is left to the forced-split
        # path above / ReportLab's own _postponed "too large" guard, so this cannot loop.
        frame = getattr(self, '_frame', None)
        if frame is not None and not frame._atTop:
            measure_width = self.availWidth or self._width
            _, r0_height = r0.wrap(measure_width, frame._aH)
            if availHeight + rl_config._FUZZ < r0_height <= frame._aH + rl_config._FUZZ:
                return []

        # Now we need to add any footer styles back on to the end (with all their cell ranges shifted)
        header_row_data = []
        header_row_heights = []
        header_row_styles = []
        header_cell_styles = []
        header_row_variables = []
        header_row_properties = []
        header_keep_with_next = []
        header_commands = []
        blank_header_data = []

        if header_index is not None:
            insert_pagebreak = True
            header_data = self.headers[header_index]
            try:
                header_row_data = self.merge_variables_into_data(header_data.row_data, self.variables[n - 1])
            except (IndexError, KeyError):
                # If there are no variables supplied (i.e. it's a static header)
                header_row_data = header_data.row_data
            header_row_heights = header_data.row_heights

            for i in range(header_data.row_length):
                ncols = len(header_row_data[i])
                cellcols = []
                for j in range(ncols):
                    cellcols.append(CellStyle('header_footer'))
                header_cell_styles.append(cellcols)
            header_row_variables = [{} for _ in header_row_data]
            header_keep_with_next = [False for _ in header_row_data]
            blank_header_data = [None for _ in header_row_data]
            header_row_properties = [{'row_type': 'HEADING', 'SPLITTABLE': False} for _ in header_row_data]
            header_row_data = self.normalizeData(header_row_data)
            header_commands = header_data.commands
        
        inserted_header_data = []
        inserted_header_heights = []
        inserted_cell_styles = []
        inserted_row_headers = []
        addition_len = 0
        repeat_rows = self.repeatRows
        inserted_row = False
        keep_header = bool(self.keep_header_rows and 'true' in self.keep_header_rows[:r0_end] and
                           (n >= len(self.keep_header_rows) or self.keep_header_rows[n] != 'true'))

        # Progress guard, checked before anything below mutates this table. A remainder that starts
        # with a kept header put back by the split that made it gets that kept header back again.
        # If this split places none of its data rows (only its leading repeated, header and kept
        # header rows), r1 is this table again and ReportLab would split it forever, e.g. when a
        # row is too tall to sit under a kept header. Refuse, so ReportLab raises its "too large"
        # error instead. Counting rows is not enough: r1 may be as long yet differ, as when the
        # header changes to a longer one, or a kept header that was an original row (perhaps with
        # break="true") is replaced by a plain copy.
        if keep_header and self._kept_header_inserted and n <= self._leading_rows:
            return []

        if keep_header:
            for i, value in enumerate(reversed(self.keep_header_rows[:r0_end])):
                if value == 'true':
                    inserted_row = True
                    header_row = data[r0_end - (i + 1)]
                    inserted_header_data.append(header_row)
                    inserted_header_heights.append(self._argH[r0_end - (i + 1)])
                    inserted_row_headers.append('true')
                    cell_styles = self._cellStyles[r0_end - (i + 1)]
                    for cell_style in cell_styles:
                        cell_style.name = "(%s, %s)" % (str(n), cell_style.name.split(',')[1].lstrip(' ').rstrip(')'))
                    inserted_cell_styles.append(cell_styles)
                    addition_len += 1
                    
                    new_colspans = []
                    # ReportLab only sets _colSpanCells when the table has spans
                    for col_span in getattr(self, '_colSpanCells', []):
                        if col_span[1] >= n:
                            col_span = (col_span[0], col_span[1] + 1)
                        elif col_span[1] == r0_end - (i + 1):
                            new_colspans.append(col_span)
                            col_span = (col_span[0], n)
                        new_colspans.append(col_span)
                    self._colSpanCells = new_colspans
                    
                    new_span_commands = []
                    for span_cmd in self._spanCmds:
                        if span_cmd[1][1] < n <= span_cmd[2][1]:
                            # a row span cut by this split: what is left starts below the kept header
                            span_cmd = (span_cmd[0], (span_cmd[1][0], n + 1), (span_cmd[2][0], span_cmd[2][1] + 1))
                        elif span_cmd[1][1] >= n:
                            span_cmd = (span_cmd[0],
                                        (span_cmd[1][0], span_cmd[1][1] + 1),
                                        (span_cmd[2][0], span_cmd[2][1] + 1))
                        elif span_cmd[1][1] == r0_end - (i + 1):
                            new_span_commands.append(span_cmd)
                            span_cmd = (span_cmd[0], (span_cmd[1][0], n), (span_cmd[2][0], n))
                        new_span_commands.append(span_cmd)
                    self._spanCmds = new_span_commands
                    
                    new_bckgrd_commands = []
                    for bckgrd_cmd in self._bkgrndcmds:
                        if bckgrd_cmd[1][1] >= n:
                            bckgrd_cmd = (bckgrd_cmd[0],
                                          (bckgrd_cmd[1][0], bckgrd_cmd[1][1] + 1),
                                          (bckgrd_cmd[2][0], bckgrd_cmd[2][1] + 1),
                                          bckgrd_cmd[3])
                        elif bckgrd_cmd[1][1] == r0_end - (i + 1):
                            new_bckgrd_commands.append(bckgrd_cmd)
                            bckgrd_cmd = (bckgrd_cmd[0],
                                          (bckgrd_cmd[1][0], n),
                                          (bckgrd_cmd[2][0], n),
                                          bckgrd_cmd[3])
                        new_bckgrd_commands.append(bckgrd_cmd)
                    self._bkgrndcmds = new_bckgrd_commands
                    
                    new_a_list = []
                    for a in A:
                        if a[1][1] == n and a[2][1] == n:
                            new_a_list.append(a)
                        
                        if a[1][1] >= n - 1:
                            new_a1 = a[1][1] + 1
                        else:
                            new_a1 = a[1][1]
                        
                        if a[2][1] >= n - 1:
                            new_a2 = a[2][1] + 1
                        else:
                            new_a2 = a[2][1]
                        
                        try:
                            if len(a) == 5:
                                new_a = (a[0], (a[1][0], new_a1), (a[2][0], new_a2), a[3], a[4])
                            else:
                                new_a = (
                                    a[0], (a[1][0], new_a1), (a[2][0], new_a2), a[3], a[4], a[5], a[6], a[7], a[8],
                                    a[9])
                            new_a_list.append(new_a)
                        except:
                            from reportlab.platypus.doctemplate import LayoutError
                            raise LayoutError("Encountered an error whilst calculating new "
                                              "lines for keep header split command: %s" % str(a))
                    A = new_a_list
                    break
        
        # Construct the R1 row data, heights and cell styles.
        # NB. this should work even if repeatRows is 0 (resulting in empty lists, which collapse to nothing)
        r1_table_data = {
            'row_data': data[:repeat_rows] + header_row_data + inserted_header_data + data[n:],
            'row_variables': ([{} for _ in data[:repeat_rows]] + header_row_variables +
                              [{} for _ in range(addition_len)] + self.variables[n:]),
            'row_properties': ([{} for _ in data[:repeat_rows]] + header_row_properties +
                               [{} for _ in range(addition_len)] + self.properties[n:]),
            'keep_with_next': ([{} for _ in data[:repeat_rows]] + header_keep_with_next +
                               [{} for _ in range(addition_len)] + self.keep_with_next[n:]),
            'headers_index': ([None for _ in data[:repeat_rows]] + blank_header_data +
                              [None for _ in range(addition_len)] + self.headers_index[n:]),
            'footers_index': ([None for _ in data[:repeat_rows]] + blank_header_data +
                              [None for _ in range(addition_len)] + self.footers_index[n:]),
        }
        
        # In the order of r1_table_data['row_data']: repeated rows, header, kept header, the rest.
        # That is the order the style commands below are moved into, so each row keeps its own.
        r1_row_heights = self._argH[:repeat_rows] + header_row_heights + inserted_header_heights + self._argH[n:]
        r1_cell_styles = self._merge_cell_styles(first=self._cellStyles[:repeat_rows],
                                                 headers=header_cell_styles,
                                                 last=self._cellStyles[n:],
                                                 inserted_row=inserted_row)
        at = repeat_rows + len(header_row_data)
        r1_cell_styles[at:at] = inserted_cell_styles
        # One entry per r1 row, in the order of r1_table_data['row_data'], so that later splits of r1
        # index the right rows. The repeated and header rows are never kept headers themselves.
        r1_keep_header_rows = ([None] * (repeat_rows + len(header_row_data)) + inserted_row_headers +
                               (self.keep_header_rows or [])[n:])
        
        r1 = EnhancedTable(r1_table_data,
                           col_widths=self._colWidths,
                           row_heights=r1_row_heights,
                           repeat_rows=repeat_rows, repeat_cols=repeat_cols,
                           split_by_row=split_by_row, normalized_data=1,
                           cell_styles=r1_cell_styles,
                           ident=ident,
                           headers=self.headers,
                           footers=self.footers,
                           min_rows_after_header=self.min_rows_after_header,
                           min_rows_before_total=self.min_rows_before_total,
                           _calc_row_splits=False,
                           colpositions=self._colpositions,
                           keep_header_rows=r1_keep_header_rows)
        r1._kept_header_inserted = inserted_row
        r1._leading_rows = repeat_rows + len(header_row_data) + addition_len

        # Need to account for any header rows added when we call the following otherwise the row
        # styles will get out of step

        header_rows = len(header_row_data)
        if repeat_rows > 0 or header_rows > 0:
            # the method _cr_1_1_enhanced moves all table row commands (styles) down by adjusting their ranges
            # It leaves styles affecting rows 0 - repeat_rows
            r1._cr_1_0(HEADER_FOOTER, header_commands, doInRowSplit)
            r1._cr_1_1_enhanced(n, repeat_rows, header_rows, A)
            r1._cr_1_1_enhanced(n, repeat_rows, header_rows, self._bkgrndcmds)
            r1._cr_1_1_enhanced(n, repeat_rows, header_rows, self._spanCmds)
            r1._cr_1_1_enhanced(n, repeat_rows, header_rows, self._nosplitCmds)
        else:
            # the method _cr_1_0 moves all line commands down up by n rows
            r1._cr_1_0(n - header_rows, A, doInRowSplit)
            r1._cr_1_0(n - header_rows, self._bkgrndcmds, doInRowSplit)
            r1._cr_1_0(n - header_rows, self._spanCmds, doInRowSplit)
            r1._cr_1_0(n - header_rows, self._nosplitCmds, doInRowSplit)

        # Now we need to add back in the styles for the header rows (leaving their start/end positions as-is).
        if header_rows:
            r1._add_offset_commands(repeat_rows, header_row_styles)

        r0.split_tall_rows = r1.split_tall_rows = self.split_tall_rows
        r0.hAlign = r1.hAlign = self.hAlign
        r0.vAlign = r1.vAlign = self.vAlign
        self.onSplit(r0)
        self.onSplit(r1)

        if insert_pagebreak:
            # The remainder starts at the top of a fresh frame. Not marked as postponed: in a page
            # of several frames ReportLab may still move it on to a taller one.
            return [r0, PageBreak(), r1]
        else:
            return [r0, r1]

    def _merge_cell_styles(self, first, headers, last, inserted_row=False):
        if inserted_row:
            for cell_styles in last:
                for cell_style in cell_styles:
                    cell_style.name = cell_style.name = "(%s, %s)" % (
                        str(int(cell_style.name.split(',')[0].lstrip('('))+1),
                        cell_style.name.split(',')[1].lstrip(' ').rstrip(')'))
        
        if len(headers) == 0:
            return first + last

        if len(first) > 0:
            col_len = len(first[0])
        elif len(last) > 0:
            col_len = len(last[0])
        else:
            col_len = 0

        headers_mod = []
        for row in headers:
            header_col_len = len(row)
            if header_col_len != col_len:
                for x in range(header_col_len, col_len):
                    row.append(CellStyle('header_footer'))

            headers_mod.append(row)

        return first + headers_mod + last

    def _calc_nosplit_positions(self, _calc_row_splits):
        no_split_cmds = []
        if _calc_row_splits is True:
            # Calculate which rows are splittable based on row types as (possibly) supplied in properties
            # Add appropriate NOSPLIT commands for each one

            num_rows = len(self.data)
            for i in range(num_rows):
                row_type = self.properties[i].get('row_type', 'data').upper()
                if self.properties[i].get('nosplit', False):
                    no_split_cmds.append(('NOSPLIT', (0, i), (-1, i + 1),))
                elif row_type == 'BLANK':
                    # Don't allow the table to split just before a blank row since this means that you get a blank
                    # as the first row of the next page which a) looks dodgy and b) is hard to remove in code
                    # since all the other row styles would need adjusting. Blank lines appearing as the last row are ok
                    # as they will be removed and replaced with PageBreak objects in _splitRows
                    no_split_cmds.append(('NOSPLIT', (0, i - 1), (-1, i)))
                elif row_type in ('HEADER', 'HEADING'):
                    no_split_cmds.append(('NOSPLIT', (0, i), (-1, i + self.min_rows_after_header)))
                elif row_type == 'TOTAL':
                    no_split_cmds.append(('NOSPLIT', (-1, i - self.min_rows_before_total), (0, i)))

        return no_split_cmds

    def drawOn(self, canvas, x, y, _sW=0):
        if self.pos_x is not None and self.pos_y is not None:
            x = float(self.pos_x)
            y = float(self.pos_y)

        return super(EnhancedTable, self).drawOn(canvas, x, y, _sW)

    def wrap(self, availWidth, availHeight):
        self._calc(availWidth, availHeight)
        self.availWidth = availWidth
        if self.pos_x is not None and self.pos_y is not None:
            self._height = 0
            self.availWidth = availWidth - float(self.pos_x)

        return self._width, self._height

    # noinspection PyProtectedMember
    def calc_height_of_table(self, availHeight, availWidth, H=None, W=None):
        _ = H  # remove pep8
        H = self._argH
        if not W:
            W = _calc_pc(self._argW, availWidth)  # widths array

        hmax = lim = len(H)
        longTable = self._longTableOptimize

        if None in H or OVERFLOW_ROW in H or UNDEFINED_ROW in H:
            canv = getattr(self, 'canv', None)
            saved = None
            # get a handy list of any cells which span rows. should be ignored for sizing
            if self._spanCmds:
                rowSpanCells = self._rowSpanCells
                colSpanCells = self._colSpanCells
                spanRanges = self._spanRanges
                colpositions = self._colpositions
            else:
                colpositions = None
                rowSpanCells = colSpanCells = ()
                spanRanges = {}
            if canv:
                saved = canv._fontname, canv._fontsize, canv._leading
            H0 = H
            H = H[:]  # make a copy as we'll change it
            self._rowHeights = H
            spanCons = {}

            find_types = []
            if None in H:
                find_types.append(None)
            if OVERFLOW_ROW in H:
                find_types.append(OVERFLOW_ROW)
            if UNDEFINED_ROW in H:
                find_types.append(UNDEFINED_ROW)

            while None in H or OVERFLOW_ROW in H or UNDEFINED_ROW in H:
                i = None
                next_find_type = None
                for find_type in find_types:
                    if find_type in H:
                        find_type_index = H.index(find_type)
                        if i is None or find_type_index < i:
                            i = find_type_index
                            next_find_type = find_type

                V = self._cellvalues[i]  # values for row i
                S = self._cellStyles[i]  # styles for row i
                h = 0

                for j, (v, s, w) in enumerate(list(zip(V, S, W))):  # value, style, width (lengths must match)
                    ji = j, i
                    if next_find_type == OVERFLOW_ROW:
                        s.leading = 1
                    span = spanRanges.get(ji, None)
                    if ji in rowSpanCells and not span:
                        continue  # don't count it, it's either occluded or unreliable
                    else:
                        if isinstance(v, (tuple, list, Flowable)):
                            if isinstance(v, Flowable):
                                v = (v,)
                            else:
                                v = flatten(v)
                            v = V[j] = self._cellListProcess(v, w, None)
                            if w is None and not self._canGetWidth(v):
                                raise ValueError("Flowable %s in cell(%d,%d) can't have auto width in\n%s" % (
                                    v[0].identity(30), i, j, self.identity(30)))
                            if canv:
                                canv._fontname, canv._fontsize, canv._leading = s.fontname, s.fontsize, s.leading or 1.2 * s.fontsize
                            if ji in colSpanCells:
                                if not span:
                                    continue
                                w = max(colpositions[span[2] + 1] - colpositions[span[0]], w)
                            dW, t = self._listCellGeom(v, w or self._listValueWidth(v), s)
                            if canv:
                                canv._fontname, canv._fontsize, canv._leading = saved
                            dW = dW + s.leftPadding + s.rightPadding
                            if not rl_config.allowTableBoundsErrors and dW > w:
                                from reportlab.platypus.doctemplate import LayoutError
                                raise LayoutError(
                                    "Flowable %s (%sx%s points) too wide for cell(%d,%d) (%sx* points) in\n%s" % (
                                        v[0].identity(30), fp_str(dW), fp_str(t), i, j, fp_str(w), self.identity(30)))
                        else:
                            v = (v is not None and str(v) or '').split("\n")
                            t = (s.leading or 1.3 * s.fontsize) * len(v)
                        t += s.bottomPadding + s.topPadding
                        if span:
                            r0 = span[1]
                            r1 = span[3]
                            if r0 != r1:
                                x = r0, r1
                                spanCons[x] = max(spanCons.get(x, t), t)
                                t = 0
                    if t > h:
                        h = t  # record a new maximum
                H[i] = h
                # we can stop if we have filled up all available room
                if longTable:
                    hmax = i + 1  # we computed H[i] so known len == i+1
                    height = int(sum(H[:hmax]) + 0.5)
                    i_avail_height = int(availHeight + 0.5)
                    if height > i_avail_height:
                        # we can terminate if all spans are complete in H[:hmax]
                        if spanCons:
                            msr = max(x[1] for x in spanCons.keys())  # RS=[endrowspan,.....]
                            if hmax > msr:
                                while None in H:
                                    next_none = H.index(None)
                                    H[next_none] = UNDEFINED_ROW
                                break
            if UNDEFINED_ROW not in H and OVERFLOW_ROW not in H:
                hmax = lim

            if spanCons:
                try:
                    spanFixDim(H0, H, spanCons)
                except:
                    annotateException(
                        '\nspanning problem in %s hmax=%s lim=%s avail=%s x %s\nH0=%r H=%r\nspanCons=%r' % (
                            self.identity(), hmax, lim, availWidth, availHeight, H0, H, spanCons))

        # iterate backwards through the heights to get rowpositions in reversed order
        self._rowpositions = j = []
        height = c = 0

        for i in range(hmax - 1, -1, -1):
            j.append(height)
            y = H[i] - c
            t = height + y
            c = (t - height) - y
            height = t
        j.append(height)
        j.reverse()  # reverse the reversed list of row positions
        return height, hmax

    def _calc_height(self, availHeight, availWidth, H=None, W=None):
        height, height_max = self.calc_height_of_table(availHeight, availWidth, H, W)
        if self.check_break and KEEP_TYPE_BREAK in self.keep_with_next:
            self._height = availHeight + 1
        else:
            self._height = height
        self._hmax = height_max

    def get_height(self):
        height, _ = self.calc_height_of_table(10000, 10000)
        return height

    def get_width(self):
        self._calc_width(10000)
        return self._width

    def spanFixDim(self, V0, V, spanCons, lim=None, FUZZ=rl_config._FUZZ):
        """
        Assigned the row height to row span fields. Report lab version equalised the spacing across all
        reports. We changed this to only do it on the last row of the col span
        :param V0:
        :param V:
        :param spanCons:
        :param lim:
        :param FUZZ:
        :return:
        """

        # assign required space to variable rows equally to existing calculated values
        M = {}
        if not lim:
            lim = len(V0)  # in longtables the row calcs may be truncated

        # we assign the largest spaces first hoping to get a smaller result
        for v, (x0, x1) in reversed(sorted(((iv, ik) for ik, iv in spanCons.items()))):
            if x0 >= lim:
                continue
            x1 += 1
            t = sum([V[x] + M.get(x, 0) for x in range(x0, x1-1)])

            if t >= v - FUZZ:
                continue  # already good enough

            X = [x for x in range(x0, x1) if V0[x] is None]  # variable candidates
            if not X:
                continue  # something wrong here mate

            M[X[-1]] = v - t

        for x, v in M.items():
            V[x] = v
