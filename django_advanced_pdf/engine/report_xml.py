import bisect
import copy
import re
from io import StringIO, BytesIO

from lxml import etree
from reportlab.lib.colors import HexColor, black
from reportlab.lib.units import mm
from reportlab.platypus import ActionFlowable, TableStyle, PageBreak, Spacer, Table
from reportlab.platypus.flowables import Flowable, PageBreakIfNotEmpty
from svglib.svglib import SvgRenderer

from .enhanced_paragraph.enhanced_paragraph import EnhancedParagraph
from .enhanced_paragraph.style import EnhancedParagraphStyle
from .enhanced_table.data import EnhancedTableData
from .enhanced_table.enhanced_tables import OVERFLOW_ROW, EnhancedTable, HEADER_FOOTER, KEEP_TYPE_END, KEEP_TYPE_START, \
    KEEP_TYPE_MIDDLE, KEEP_TYPE_SPAN, KEEP_TYPE_NA, KEEP_TYPE_BREAK
from .png_images import insert_image, insert_obj
from django_advanced_pdf.engine.svg_tools.svg_ruler import SVGScaledRuler
from django_advanced_pdf.engine.svg_tools.svg_scaler import SVGScaler
from .svg_tools.svg_scaled_renderer import SvgScaledRenderer
from .utils import DocTemplate, get_page_size_from_element, intcomma_currency, ColumnWidthPercentage, \
    MyTDUserHtmlParser, \
    get_boolean_value, ReportXMLError, ObjectPosition
from .sections import KeepOnPage, SectionSpacer, is_true, mark_flowable, scale_text, section_choice
from .table_styles import TableStyleCommands
from ..pagers.base import BasePager
from ..pagers.border import BorderPager

try:
    # The characters ReportLab breaks lines at: Python's whitespace but the no-break space, and the zero width space.
    from reportlab.platypus.paragraph import _wsc as WHITESPACE
except ImportError:  # pragma: no cover - a ReportLab that names it otherwise
    WHITESPACE = ''.join(chr(code) for code in range(0x3001) if chr(code).isspace() and code != 0xa0) + chr(0x200b)

# A piece of a cell's XML as split_part_into_lines reads it: a tag, an entity, a run of whitespace, or a character.
PIECE_TOKENS = re.compile(r'<[^<>]*>|&#?\w+;|[%(ws)s]+|[^<&%(ws)s]|[<&]' % {'ws': re.escape(WHITESPACE)})


class ReportXML(object):
    pager_types = {'borders': BorderPager}
    default_pager = BasePager
    doc_template_class = DocTemplate

    entities = [
        (u'lsquo', u'‘'),
        (u'rsquo', u'’'),
        (u'ldquo', u'“'),
        (u'rdquo', u'”'),
        (u'quot', u'"'),
        (u'frasl', u'/'),
        (u'hellip', u'…'),
        (u'ndash', u'–'),
        (u'mdash', u'—'),
        (u'nbsp', u' '),
        (u'not', u'¬'),
        (u'iexcl', u'¡'),
        (u'cent', u'¢'),
        (u'pound', u'£'),
        (u'euro', u'€'),
        (u'curren', u'¤'),
        (u'yen', u'¥'),
        (u'brvbar', u'¦'),
        (u'sect', u'§'),
        (u'uml', u'¨'),
        (u'die', u'¨'),
        (u'copy', u'©'),
        (u'ordf', u'ª'),
        (u'laquo', u'«'),
        (u'reg', u'®'),
        (u'plusmn', u'±'),
        (u'sup2', u'²'),
        (u'sup3', u'³'),
        (u'frac14', u'¼'),
        (u'frac12', u'½'),
        (u'frac34', u'¾'),
        (u'rsquo', u'’'),
    ]

    def __init__(self, object_lookup=None, pager_kwargs=None, test_mode=False, status_method=None, layout=None):
        self.styles = {}
        # Per-section choices, keyed by a <section>'s key: {'page_break': bool, 'space_above': mm,
        # 'font_scale': 1.1}.
        self.layout = layout or {}
        # The sections met while reading the xml, in order, and after a build where each one landed.
        self.sections = []
        self.layout_report = None
        if object_lookup is not None:
            self.object_lookup = object_lookup
        else:
            self.object_lookup = {}
        self.background_image_first = None
        self.background_image_remaining = None
        self.background_image_footer = None

        self.styles = {}
        self.border_left_first = 0
        self.border_right_first = 0
        self.border_top_first = 0
        self.border_bottom_first = 0
        self.border_left_continuation = 0
        self.border_right_continuation = 0
        self.border_top_continuation = 0
        self.border_bottom_continuation = 0
        self.root_element = 0
        self.page_style = None
        self.test_mode = test_mode
        self.status_method = status_method
        self.held_variables = None
        self.has_potential_xml_errors = False
        self.pager_blocks = []
        # The heights of the first page's frame and the continuation pages', in points, and the page size; set by
        # make_pdf.
        self.frame_heights = None
        self.page_size = None
        # While a row of a table in the page flow is read, what gives the least room the table takes from the page
        # the row lands on, in points: (on the table's first page, on a later page, or None where the row is the
        # table's first and so is always on its first page). None while reading a row whose overflow pieces are
        # never cut. See overflow_row_room.
        self.overflow_room_taken = None
        self._pager_blocks_height = (0, 0)  # (how many pager blocks, their height), as pager_blocks_height measured

        if pager_kwargs is None:
            self.pager_kwargs = {}
        else:
            self.pager_kwargs = pager_kwargs

    def load_xml_and_make_pdf(self, xml, add_doctype=True, background_image_first=None,
                              background_image_remaining=None, background_image_footer=None):

        self.background_image_first = background_image_first
        self.background_image_remaining = background_image_remaining
        self.background_image_footer = background_image_footer

        self.update_status("Loading")
        self._has_potential_xml_errors = False
        if add_doctype:
            xml = self.get_doc_type() + xml

        try:
            parser = etree.XMLParser(remove_blank_text=True, resolve_entities=True, recover=False, strip_cdata=False)
            tree = etree.parse(StringIO(xml), parser)
        except etree.XMLSyntaxError:
            self.has_potential_xml_errors = True
            parser = etree.XMLParser(remove_blank_text=True, resolve_entities=True, recover=True, strip_cdata=False)
            tree = etree.parse(StringIO(xml), parser)

        root = tree.getroot()
        result = BytesIO()
        self.make_pdf(root, result)
        result.seek(0)
        return result

    @property
    def has_potential_xml_errors(self):
        """Getter for has_potential_xml_errors property."""
        return self._has_potential_xml_errors

    @has_potential_xml_errors.setter
    def has_potential_xml_errors(self, value):
        """Setter for has_potential_xml_errors property."""
        if not isinstance(value, bool):
            raise ValueError("has_potential_xml_errors must be a boolean value.")

        self._has_potential_xml_errors = value

    def get_object(self, element, page_height=None, page_width=None, top_border=None, bottom_border=None):
        display_object = None
        object_id = element.get('id', "")
        if object_id != "":
            if object_id in self.object_lookup.keys():
                display_object = self.object_lookup[object_id]
            else:
                try:
                    object_id = int(object_id)
                    if object_id in self.object_lookup.keys():
                        display_object = self.object_lookup[object_id]
                except ValueError:
                    pass
        else:
            display_object = insert_obj(element)
        if page_height is not None and page_width is not None:
            return self.set_object_position(element=element,
                                            display_object=display_object,
                                            page_height=page_height,
                                            page_width=page_width,
                                            top_border=top_border,
                                            bottom_border=bottom_border)
        return display_object

    def set_object_position(self, element, display_object, page_height, page_width, top_border, bottom_border):
        pos_x = element.get('pos_x', '')
        pos_y = element.get('pos_y', '')
        if pos_x != '' or pos_y != '':
            if pos_x == '':
                pos_x = 0
            else:
                pos_x = float(pos_x) * mm
            if pos_y == '':
                pos_y = 0
            else:
                pos_y = float(pos_y) * mm

            ref_is_top = element.get('pos_y_ref', 'top') == 'top'
            ref_is_right = element.get('pos_x_ref', 'left') == 'right'
            ignore_margin = get_boolean_value(element.get('ignore_margin'))

            if ref_is_top:
                page_height *= mm
                height = display_object.drawHeight
                new_pos_y = page_height - (float(pos_y) + height)
                if ignore_margin and top_border is not None:
                    new_pos_y += float(top_border)
            else:
                new_pos_y = float(pos_y)
                if ignore_margin and bottom_border is not None:
                    new_pos_y -= float(bottom_border)
            if ref_is_right:
                page_width *= mm
                width = display_object.drawWidth
                new_pos_x = page_width - (float(pos_x) + width)
            else:
                new_pos_x = pos_x

            display_object = ObjectPosition([display_object], pos_x=new_pos_x, pos_y=new_pos_y)
        return display_object

    def make_pdf(self, root_element, file_buffer):
        title = root_element.get('title')
        page_size = get_page_size_from_element(element=root_element)

        pager = self.setup_pager(page_size=page_size,
                                 root_element=root_element)

        story = []
        self.sections = []
        page_width = (pager.page_width() - pager.pageused.left - pager.pageused.right) / mm
        page_height = (pager.page_height() - pager.pageused.top - pager.page_used_bottom()) / mm
        self.page_size = page_size
        self.frame_heights = self.get_frame_heights(pager=pager, page_size=page_size)
        self.process_xml(root_element=root_element,
                         story=story,
                         page_width=page_width,
                         page_height=page_height,
                         top_border=pager.pageused.top,
                         bottom_border=pager.pageused.bottom)

        doc = self.doc_template_class(heading=title,
                                      pager=pager,
                                      filename=file_buffer,
                                      pagesize=page_size,
                                      pager_blocks=self.pager_blocks)

        doc.build(story, canvasmaker=self.canvasmaker)
        self.layout_report = doc.section_report(self.sections) if self.sections else None

    @staticmethod
    def get_frame_heights(pager, page_size):
        """
        The most the first page's frame and the continuation pages' can hold, in points, as (first, continuation):
        the page less the margins and the room the pager keeps, as DocTemplate builds the frames. Pager blocks
        take more away from both (pager_blocks_height).
        """
        heights = []
        for first_page in (True, False):
            margins = pager.margins(first_page=first_page)
            page_used = pager.get_page_used(first_page=first_page)
            heights.append(page_size[1] - page_used['top'] - margins['top'] - page_used['bottom'] - margins['bottom'])
        return tuple(heights)

    def pager_blocks_height(self):
        """
        The room the pager blocks read so far take from every page's frame, in points: DocTemplate takes the
        top blocks and the bottom ones off both frames, measured as its prepass_pager_block measures them.
        """
        if self._pager_blocks_height[0] != len(self.pager_blocks):
            height = 0
            for pager_block in self.pager_blocks:
                for display_object in pager_block['display_objects']:
                    if display_object is not None:
                        block_height, _ = display_object.calc_height_of_table(self.page_size[0], self.page_size[1])
                        height += block_height
            self._pager_blocks_height = (len(self.pager_blocks), height)
        return self._pager_blocks_height[1]

    def overflow_row_room(self):
        """
        The most room a row of the table being read can have on any page, in points, or None where its
        overflow pieces are never cut: a table drawn at a set position, in a pager block or inside a cell
        never breaks across pages, so cutting could only change how it looks.

        A row is on the table's first page, after the rows before it, or on a later page, which is never the
        first page, after the table's repeated header; the pager blocks take their room from every page. The
        room is never less than the row has on either, so a row is never cut for want of room it has:
        - a row before it is counted at its set height, or else at the least ReportLab can make it: the tallest
          of its cells, each its paragraph's lines at its width inside its padding, and its padding above and
          below; a cell spread over several rows is not counted;
        - the header counted is the least of those in force at any row so far;
        - the footer is drawn only where the table breaks after the row, so it is not counted, and neither is a
          header kept for a split (keep_header_for_split), what comes before the table on its first page, nor
          pager blocks given after the table.
        """
        if self.overflow_room_taken is None or self.frame_heights is None:
            return None
        taken_first, taken_later = self.overflow_room_taken()
        first_page, continuation = self.frame_heights
        pager_blocks = self.pager_blocks_height()
        room = max(first_page, continuation) - pager_blocks - taken_first
        if taken_later is not None:
            room = max(room, continuation - pager_blocks - taken_later)
        return room

    def get_pager(self, *args, **kwargs):
        return self.pager_types.get(self.page_style, self.default_pager)(*args, **kwargs)

    def setup_pager(self, page_size, root_element):
        self.root_element = root_element
        title = root_element.get('title')
        self.page_style = root_element.get('page_style')

        self.border_left_first = float(root_element.get('border_left_first', 0))
        self.border_right_first = float(root_element.get('border_right_first', 0))
        self.border_top_first = float(root_element.get('border_top_first', 0))
        self.border_bottom_first = float(root_element.get('border_bottom_first', 0))

        self.border_left_continuation = float(root_element.get('border_left_continuation',
                                                               self.border_left_first))
        self.border_right_continuation = float(root_element.get('border_right_continuation',
                                                                self.border_right_first))
        self.border_top_continuation = float(root_element.get('border_top_continuation',
                                                              self.border_top_first))
        self.border_bottom_continuation = float(root_element.get('border_bottom_continuation',
                                                                 self.border_bottom_first))

        for name, value in root_element.attrib.items():
            if name.startswith('pager_'):
                name = name[6:]
                if name not in self.pager_kwargs:
                    self.pager_kwargs[name] = value

        return self.get_pager(heading=title,
                              filename=title,
                              pagesize=page_size,
                              border_left_first=self.border_left_first * mm,
                              border_right_first=self.border_right_first * mm,
                              border_top_first=self.border_top_first * mm,
                              border_bottom_first=self.border_bottom_first * mm,
                              border_left_continuation=self.border_left_continuation * mm,
                              border_right_continuation=self.border_right_continuation * mm,
                              border_top_continuation=self.border_top_continuation * mm,
                              border_bottom_continuation=self.border_bottom_continuation * mm,
                              background_image_first=self.background_image_first,
                              background_image_remaining=self.background_image_remaining,
                              background_image_footer=self.background_image_footer,
                              test_mode=self.test_mode,
                              status_method=self.update_status,
                              root_element=self.root_element,
                              **self.pager_kwargs)

    def canvasmaker(self, *args, **kwargs):
        return self.get_pager(*args,
                              footer_field='',
                              border_left_first=self.border_left_first * mm,
                              border_right_first=self.border_right_first * mm,
                              border_top_first=self.border_top_first * mm,
                              border_bottom_first=self.border_bottom_first * mm,
                              border_left_continuation=self.border_left_continuation * mm,
                              border_right_continuation=self.border_right_continuation * mm,
                              border_top_continuation=self.border_top_continuation * mm,
                              border_bottom_continuation=self.border_bottom_continuation * mm,
                              background_image_first=self.background_image_first,
                              background_image_remaining=self.background_image_remaining,
                              background_image_footer=self.background_image_footer,
                              test_mode=self.test_mode,
                              status_method=self.update_status,
                              root_element=self.root_element,
                              **self.pager_kwargs,
                              **kwargs)

    def process_xml(self, root_element, story, page_width, page_height, top_border, bottom_border):
        self.styles = {}
        for child in root_element.getchildren():
            self.process_element(element=child,
                                 story=story,
                                 page_width=page_width,
                                 page_height=page_height,
                                 top_border=top_border,
                                 bottom_border=bottom_border)

        if len(story) == 0:
            raise ReportXMLError("No data")

    def process_element(self, element, story, page_width, page_height, top_border, bottom_border):
        """One top-level element of the xml, appended to the story. A subclass can extend this to add tags."""
        current_tag = element.tag.lower()
        if current_tag == "table":
            table = self.process_table(element,
                                       table_width=page_width,
                                       page_height=page_height,
                                       page_width=page_width,
                                       top_border=top_border,
                                       bottom_border=bottom_border,
                                       flowed=True)
            if table is not None:
                story.append(table)

        elif current_tag == "style":
            self.process_style_element(element.text)
        elif current_tag == "p":
            story.append(self.process_paragraph_element(element))
        elif current_tag == "page_break":
            story.append(PageBreak())
        elif current_tag == "spacer":
            story.append(self.process_spacer_tag(element))
        elif current_tag == "obj":
            story.append(self.get_object(element=element,
                                         page_height=page_height,
                                         page_width=page_width,
                                         top_border=top_border,
                                         bottom_border=bottom_border))
        elif current_tag == "pagers":
            self.process_pagers(element=element,
                                page_width=page_width,
                                page_height=page_height)
        elif current_tag == "section":
            self.process_section(element=element,
                                 story=story,
                                 page_width=page_width,
                                 page_height=page_height,
                                 top_border=top_border,
                                 bottom_border=bottom_border)

    def process_section(self, element, story, page_width, page_height, top_border, bottom_border):
        """A <section key="..." label="..." break="true|false" split="true|false"> around top-level elements.

        Printed with no layout, a section is exactly its children: ``break="true"`` puts the same PageBreak a
        <page_break/> would. ``self.layout[key]`` can turn that break on or off (``page_break``), put space
        above the section (``space_above``, in mm) and print its text larger or smaller (``font_scale``): every
        font size and line spacing in it, with widths, pictures and lines left as they are, so the text wraps
        afresh. ``keep`` holds the section on the page it starts on, shrunk a little if need be, unless it is too
        tall (``KeepOnPage``). Every flowable is marked with the key, so the build can report the page each section starts and
        ends on (``layout_report``).

        Sections do not nest: one inside another prints as part of the outer section, its own break and layout
        ignored, so every flowable belongs to one section and the report lists them in print order.
        """
        if getattr(self, '_in_section', False):
            for child in element.getchildren():
                self.process_element(element=child,
                                     story=story,
                                     page_width=page_width,
                                     page_height=page_height,
                                     top_border=top_border,
                                     bottom_border=bottom_border)
            return
        key = element.get('key') or f'section{len(self.sections) + 1}'
        taken = {section['key'] for section in self.sections}
        if key in taken:
            number = 2
            while f'{key}#{number}' in taken:
                number += 1
            key = f'{key}#{number}'

        choice = section_choice(self.layout.get(key))
        content = []
        self._in_section = True
        try:
            for child in element.getchildren():
                self.process_element(element=child,
                                     story=content,
                                     page_width=page_width,
                                     page_height=page_height,
                                     top_border=top_border,
                                     bottom_border=bottom_border)
        finally:
            self._in_section = False
        if not content:
            return
        scale_text(content, choice['font_scale'])

        default_break = is_true(element.get('break'))
        lead = []
        if choice['page_break'] is None:
            if default_break:
                lead.append(PageBreak())
        elif choice['page_break']:
            # Asked for on this print: no blank page when the section already starts one.
            lead.append(PageBreakIfNotEmpty())
        if choice['space_above']:
            lead.append(SectionSpacer(0, choice['space_above'] * mm))

        outcome = {}
        if choice['keep'] and not any(isinstance(flowable, (ActionFlowable, PageBreak)) for flowable in content):
            for flowable in content:  # marked too, for when they are handed back to flow on
                mark_flowable(flowable, key)
            content = [KeepOnPage(content, outcome)]
        for flowable in lead:
            mark_flowable(flowable, key, lead=True)
        for flowable in content:
            mark_flowable(flowable, key)
        story.extend(lead + content)
        self.sections.append({'key': key,
                              'label': element.get('label') or key,
                              'split': is_true(element.get('split')),
                              'break': default_break,
                              'kept': outcome})

    def process_style_element(self, style_text):
        """
        This implement the style element just like CSS in html does
        :param style_text:
        """
        for match in re.finditer(r"(\w+)[\s\r\n]*{([:;\w\s\r\n-.,]+)\}", style_text):
            style_name = match.group(1)
            style_css = match.group(2)
            style_css = style_css.strip(" \r\n")
            self.styles[style_name] = style_css

    def process_table(self, table, table_width, page_height=None, page_width=None, top_border=None, bottom_border=None,
                      flowed=False):
        """
        This implements tables using EnhanceTable
        :param page_height:
        :param page_width:
        :param table:
        :param table_width:
        :param top_border:
        :param bottom_border:
        :param flowed: whether the table is laid out in the page flow, where it can break across pages, rather
                       than inside a cell or a pager block
        """
        # A table in a cell is read in the middle of its outer table's row.
        outer_room_taken = self.overflow_room_taken
        try:
            return self._process_table(table=table, table_width=table_width, page_height=page_height,
                                       page_width=page_width, top_border=top_border, bottom_border=bottom_border,
                                       flowed=flowed)
        finally:
            self.overflow_room_taken = outer_room_taken

    def _process_table(self, table, table_width, page_height, page_width, top_border, bottom_border, flowed):
        main_data = []
        main_styles = TableStyleCommands()
        main_span = {}

        headers = []
        footers = []

        headers_index = []
        footers_index = []
        current_header_index = None
        current_footer_index = None

        row_heights = []
        keep_data = []
        other_styles = {}
        held_cells = {}
        
        keep_header_rows = []

        self.process_css_for_table(table, main_styles, other_styles)

        if get_boolean_value(table.get('hidden')):
            return None

        min_rows_top = int(table.get('min_rows_top', 0))
        min_rows_bottom = int(table.get('min_rows_bottom', 0))

        rows_variables = []
        variables = {}
        if self.held_variables is not None:
            variables = {**self.held_variables}

        row_count = -1
        col_widths = []

        layout_widths = table.get('layout_widths')
        if layout_widths is not None:
            for col_width in layout_widths.split(','):
                col_widths.append(self.set_column_width(col_width))

        pos_x = table.get('pos_x')
        pos_y = table.get('pos_y')
        # Only a table in the page flow breaks across pages: one drawn at a set position never does.
        cut_overflow_pieces = flowed and (pos_x is None or pos_y is None or page_height is None)

        # What the rows read so far take from the room of the next (see overflow_row_room), worked out only when a
        # row is measured against it: the least the rows before can be, together, counted until they pass the
        # tallest frame, and the least header in force at any; with how many of each are counted.
        taken = {'rows': 0, 'least': 0, 'headers': 0, 'least_header': None}

        def least_row_height(row):
            """The least the body row at this index can be, in points (see overflow_row_room)."""
            height = row_heights[row]
            if height is not None and height != OVERFLOW_ROW:
                return height
            widths = self.process_column_widths(col_widths, table_width)
            # The cells spanning from this row, by their first column: (last column, last row); and the columns
            # inside a span over rows, and inside one across columns, which ReportLab sizes as below.
            spans = {}
            in_row_span = set()
            in_column_span = set()
            for command in main_styles:
                if command[0] == 'SPAN' and command[1][1] <= row <= command[2][1]:
                    columns = range(command[1][0], command[2][0] + 1)
                    if command[1][1] != command[2][1]:
                        in_row_span.update(columns)
                    if command[1][0] != command[2][0]:
                        in_column_span.update(columns)
                    if command[1][1] == row:
                        spans[command[1][0]] = (command[2][0], command[2][1])
            least = 0
            for column, cell in enumerate(main_data[row][:len(widths)]):
                last_column, last_row = spans.get(column, (column, row))
                if (column in in_row_span and column not in spans) or last_row != row:
                    continue  # inside another cell's span over rows, or spread over the rows it spans
                padding, leading, font_size = self.cell_text_values(main_styles, column, row, len(widths))
                horizontal, vertical = padding
                if isinstance(cell, (tuple, list, Flowable)):
                    if column in in_column_span and column not in spans:
                        continue  # a flowable inside another cell's span across columns has no height of its own
                    width = sum(widths[column:last_column + 1]) - horizontal
                    content = 0
                    if isinstance(cell, EnhancedParagraph) and width > 0:
                        content = cell.calc_text_height(avail_width=width)
                else:
                    # Text, the empty strings that hold a spanned column's place too: a line of the cell's leading
                    # for each, but in a row an overflow cell made, where ReportLab makes the leading 1.
                    lines = len(('' if cell is None else str(cell)).split('\n'))
                    content = lines * (1 if height == OVERFLOW_ROW else (leading or 1.3 * font_size))
                # ReportLab gives every cell its padding, whatever it holds.
                least = max(least, content + vertical)
            return least

        def room_taken():
            """overflow_room_taken for the row being read: (on the table's first page, on a later page)."""
            rows = len(row_heights)
            while taken['rows'] < rows and taken['least'] <= max(self.frame_heights):
                taken['least'] += least_row_height(taken['rows'])
                taken['rows'] += 1
            if not rows:
                return taken['least'], None
            # A later page starts at a row after the first, under the header in force there. Every row's is
            # counted, the first's too, which can only leave more room.
            for index in headers_index[taken['headers']:] + [current_header_index]:
                height = 0 if index is None else headers[index].rows_height
                if taken['least_header'] is None or height < taken['least_header']:
                    taken['least_header'] = height
            taken['headers'] = len(headers_index)
            return taken['least'], taken['least_header']

        held_row_span = 1
        hidden_columns = set()

        for element in table:
            if element.tag == 'tr':
                row_count += 1
                self.overflow_room_taken = room_taken if cut_overflow_pieces else None
                max_row_span, overflow_row_count = self.process_tr(tr_element=element,
                                                                   data=main_data,
                                                                   styles=main_styles,
                                                                   other_table_styles=other_styles,
                                                                   row_heights=row_heights,
                                                                   row_count=row_count,
                                                                   span=main_span,
                                                                   rows_variables=rows_variables,
                                                                   variables=variables,
                                                                   col_widths=col_widths,
                                                                   table_width=table_width,
                                                                   hidden_columns=hidden_columns,
                                                                   held_cells=held_cells)
                
                keep_row_header = element.get('keep_header_for_split')
                keep_header_rows.append(keep_row_header)

                if max_row_span > held_row_span:
                    held_row_span = max_row_span

                if held_row_span > 1 or min_rows_top > 0:
                    min_rows_top -= 1
                    keep_type = KEEP_TYPE_SPAN
                elif get_boolean_value(element.attrib.get('break')):
                    keep_type = KEEP_TYPE_BREAK
                else:
                    keep_type = KEEP_TYPE_NA
                for _ in range(overflow_row_count + 1):
                    keep_data.append(keep_type)
                    headers_index.append(current_header_index)
                    footers_index.append(current_footer_index)

                held_row_span -= 1
                row_count += overflow_row_count
            elif element.tag == 'keep':
                local_keep_data = []
                keep_type = KEEP_TYPE_START
                for child_element in element:
                    if child_element.tag == 'tr':
                        row_count += 1
                        self.overflow_room_taken = room_taken if cut_overflow_pieces else None
                        max_row_span, overflow_row_count = self.process_tr(tr_element=child_element,
                                                                           data=main_data,
                                                                           styles=main_styles,
                                                                           other_table_styles=other_styles,
                                                                           row_heights=row_heights,
                                                                           row_count=row_count,
                                                                           span=main_span,
                                                                           rows_variables=rows_variables,
                                                                           variables=variables,
                                                                           col_widths=col_widths,
                                                                           table_width=table_width,
                                                                           hidden_columns=hidden_columns,
                                                                           held_cells=held_cells)
                        
                        keep_row_header = element.get('keep_header_for_split')
                        keep_header_rows.append(keep_row_header)
                        
                        if max_row_span > held_row_span:
                            held_row_span = max_row_span
                        if held_row_span > 1 or min_rows_top > 0:
                            min_rows_top -= 1

                        for index in range(overflow_row_count + 1):
                            headers_index.append(current_header_index)
                            footers_index.append(current_footer_index)
                            local_keep_data.append(keep_type)
                            keep_type = KEEP_TYPE_MIDDLE

                        held_row_span -= 1
                        row_count += overflow_row_count

                if len(local_keep_data) > 0:
                    local_keep_data[-1] = KEEP_TYPE_END
                keep_data += local_keep_data

            elif element.tag == 'no_headers':
                current_header_index = None

            elif element.tag == 'no_footers':
                current_footer_index = None

            elif element.tag in ['header', 'footer']:
                self.overflow_room_taken = None  # a header or footer row is never cut
                is_header = element.tag == 'header'
                output = element.get('output', "0")
                if is_header and get_boolean_value(output):
                    for tr in element:
                        row_count += 1
                        _, overflow_row_count = self.process_tr(tr_element=tr,
                                                                data=main_data,
                                                                styles=main_styles,
                                                                other_table_styles=other_styles,
                                                                row_heights=row_heights,
                                                                row_count=row_count,
                                                                span=main_span,
                                                                rows_variables=rows_variables,
                                                                variables=variables,
                                                                held_cells=held_cells,
                                                                col_widths=col_widths,
                                                                hidden_columns=hidden_columns,
                                                                table_width=table_width)
                header_footer_span = {}
                header_footer_data = []
                header_footer_commands = []
                header_footer_row_height = []
                temp_rows_variables = []

                for row_index, tr in enumerate(element, HEADER_FOOTER):
                    self.process_tr(tr_element=tr,
                                    data=header_footer_data,
                                    styles=header_footer_commands,
                                    other_table_styles=other_styles,
                                    row_heights=header_footer_row_height,
                                    row_count=row_index,
                                    span=header_footer_span,
                                    rows_variables=temp_rows_variables,
                                    variables=variables,
                                    col_widths=col_widths,
                                    table_width=table_width,
                                    default_row_height=35 / mm,
                                    is_header_or_footer=True,
                                    hidden_columns=hidden_columns)

                enhanced_table_data = EnhancedTableData(row_data=header_footer_data,
                                                        row_heights=header_footer_row_height,
                                                        commands=header_footer_commands)

                if is_header:
                    current_header_index = len(headers)
                    headers.append(enhanced_table_data)
                else:
                    current_footer_index = len(footers)
                    footers.append(enhanced_table_data)

        length = len(keep_data)
        for x in range(1, min_rows_bottom + 1):
            if length - x < 0:
                break
            keep_data[length - x] = KEEP_TYPE_SPAN

        h_align, v_align = self.get_alignment_details(main_styles)

        # col_widths is shared with the header and footer rows, and they can reach further
        # across than the body does.  These widths belong to the body table, so anything past
        # the columns it actually has is dropped rather than given a share of the free width.
        # Header rows with output set are in main_data as well, so they still count.
        body_col_count = max((len(row) for row in main_data), default=0)
        if body_col_count:
            del col_widths[body_col_count:]

        new_column_widths = self.process_column_widths(col_widths, table_width)

        if main_data:
            t = EnhancedTable(table_data={'row_data': main_data,
                                          'row_variables': rows_variables,
                                          'keep_with_next': keep_data,
                                          'headers_index': headers_index,
                                          'footers_index': footers_index},
                              row_heights=row_heights,
                              repeat_rows=0,
                              headers=headers,
                              footers=footers,
                              h_align=h_align,
                              v_align=v_align,
                              col_widths=new_column_widths,
                              initial=True,
                              keep_header_rows=keep_header_rows)

            if len(rows_variables) > 0 and len(rows_variables[-1]) > 0:
                self.held_variables = rows_variables[-1]
            else:
                self.held_variables = None
        else:
            return None

        t.setStyle(TableStyle(main_styles))
        if pos_y is not None and pos_x is not None and page_height is not None:
            ref_is_top = table.get('pos_y_ref', 'top') == 'top'
            ref_is_right = table.get('pos_x_ref', 'left') == 'right'
            ignore_margin = get_boolean_value(table.get('ignore_margin'))
            if ref_is_top:
                page_height *= mm
                height = t.get_height()
                new_pos_y = page_height - (float(pos_y) + height)
                if ignore_margin and top_border is not None:
                    new_pos_y += float(top_border)
                if bottom_border is not None:
                    new_pos_y += float(bottom_border)
            else:
                new_pos_y = float(pos_y)
                if not ignore_margin and bottom_border is not None:
                    new_pos_y += float(bottom_border)
            t.pos_y = str(new_pos_y)

            if ref_is_right:
                page_width *= mm
                width = t.get_width()
                new_pos_x = page_width - (float(pos_x) + width)
            else:
                new_pos_x = pos_x
            t.pos_x = str(new_pos_x)

        return t

    @staticmethod
    def coord(x, y):
        """
        http://stackoverflow.com/questions/4726011/wrap-text-in-a-table-reportlab
        Helper class to help position flowables in Canvas objects
        """
        x, y = x * mm, 222 - y * mm
        return x, y

    def process_tr(self, tr_element, data, styles, other_table_styles,
                   row_heights, row_count, span, rows_variables, variables, col_widths, table_width, hidden_columns,
                   held_cells=None, default_row_height=None, is_header_or_footer=False):

        max_row_span = 0
        if get_boolean_value(tr_element.get('hidden')):
            return max_row_span, 0

        row_data = []
        other_styles = {}

        self.process_css_for_table(tr_element, styles, other_styles, start_row=row_count, end_row=row_count)
        offset = 0
        max_row_span = 0

        overflow_rows = []
        overflow_row_count = 0
        # The most overflow rows any cell of the row makes: every one is kept, whichever cell made it.
        most_overflow_rows = 0

        row_variables = copy.copy(variables)
        for variables_element in tr_element.iter('variables'):
            for variable in variables_element.attrib:
                value = variables_element.get(variable)
                variables[variable] = value
                row_variables[variable] = value

        for variable_element in tr_element.iter('variable'):
            variable = variable_element.attrib.get('name', '')
            value = variable_element.text
            variables[variable] = value
            row_variables[variable] = value

        for variables_element in tr_element.iter('currency_variables'):
            symbol = variables_element.attrib.get('symbol', '')

            for variable in variables_element.attrib:
                if variable == 'symbol':
                    continue
                value = float(variables_element.get(variable))
                variables[variable] = value
                row_variables[variable] = value

                symbol_name = variable + '__symbol'
                variables[symbol_name] = symbol
                row_variables[symbol_name] = symbol

                currency_variable = variable + '__currency'
                currency_value = symbol + intcomma_currency(value)

                variables[currency_variable] = currency_value
                row_variables[currency_variable] = currency_value

        for variables_element in tr_element.iter('variable_addition'):
            for variable in variables_element.attrib:
                try:
                    if variables.get(variable) is None:
                        variables[variable] = float(variables_element.get(variable))
                    else:
                        variables[variable] = float(variables.get(variable)) + float(variables_element.get(variable))
                except ValueError:
                    pass
                row_variables[variable] = variables.get(variable)
                currency_variable = variable + '__currency'
                if currency_variable in variables:
                    symbol_name = variables[variable + '__symbol']

                    currency_value = symbol_name + intcomma_currency(float(variables.get(variable)) / 100.0)

                    row_variables[currency_variable] = currency_value
                    variables[currency_variable] = currency_value

        rows_variables.append(row_variables)
        col_count = 0
        overflow_ccs_elements = []
        overflow_elements = []
        index = -1
        for td_element in tr_element:

            if td_element.tag != 'td':
                continue
            index += 1
            name = td_element.get('name')
            if name is not None and name in hidden_columns:
                continue
            if index in hidden_columns:
                continue

            hidden_column = td_element.get('hidden_column')
            show_column = td_element.get('show_column')
            col_span = int(td_element.get('colspan', "1"))
            row_span = int(td_element.get('rowspan', "1"))

            if get_boolean_value(hidden_column) or not get_boolean_value(show_column, default=True):
                if name is not None:
                    hidden_columns.add(name)
                else:
                    for h_index in range(col_span):
                        hidden_columns.add(index + h_index)
                continue
            if td_element.get('hidden'):
                continue

            # check that cell is not marked as a rowspan
            p_offset = span.get('%d-%d' % (row_count, col_count + offset), None)
            while p_offset is not None and p_offset > 0:
                for x in range(0, p_offset):
                    row_data.append('')
                offset += p_offset
                p_offset = span.get('%d-%d' % (row_count, col_count + offset), None)

            # the table column this cell actually lands in, once the colspans and rowspans that
            # pushed it along have been counted.  col_widths is indexed by this rather than by
            # col_count so that a per cell width lands on the same column the cell is placed in
            col_index = col_count + offset

            while len(col_widths) < col_index + col_span:
                col_widths.append(None)

            if row_span > max_row_span:
                max_row_span = row_span

            # get the styles for td
            self.process_css_for_table(td_element, styles, other_styles,
                                       start_col=col_count + offset,
                                       start_row=row_count,
                                       end_col=col_count + offset + col_span - 1,
                                       end_row=row_count + row_span - 1)
            
            overflow_ccs_elements.append((td_element, col_count + offset, col_count + offset + col_span - 1))

            user_html = get_boolean_value(td_element.get('user_html'))

            if len(td_element) > 0 and td_element[0].tag == 'table':
                new_table_column_widths = self.process_column_widths(col_widths, table_width)
                new_table_column_width = 0
                new_table_column_widths_count = len(new_table_column_widths)
                if index < new_table_column_widths_count:
                    for col_num in range(index, index + col_span):
                        if col_num > new_table_column_widths_count:
                            break
                        try:
                            new_table_column_width += new_table_column_widths[col_num + offset] / mm
                        except IndexError:
                            pass

                else:
                    new_table_column_width = new_table_column_widths[0] / mm
                padding = int(self.get_padding_for_cell(styles,
                                                        start_col=col_count + offset,
                                                        start_row=row_count,
                                                        end_col=-col_count + offset + col_span - 1,
                                                        end_row=-row_count + row_span - 1) / mm)
                display_object = self.process_table(td_element[0], new_table_column_width - padding)
                if display_object is None:
                    display_object = ''
            elif len(td_element) > 0 and td_element[0].tag[-3:] == 'svg':
                # TODO: merge the logic that svg and ruler both share (e.g get_padding_for_cell)
                svg = td_element[0]
                ratio = svg.attrib.get('data-ratio')
                if ratio:
                    units = svg.attrib.get('data-units') if svg.attrib.get('data-units') is not None else 'mm'
                    scaler = SVGScaler()
                    scaled_width, scaled_height = scaler.scale(ratio=ratio, units=units, svg=svg)
                    padding = self.get_padding_for_cell(styles,
                                                     start_col=col_count + offset,
                                                     start_row=row_count,
                                                     end_col=-col_count + offset + col_span,
                                                     end_row=-row_count + row_span - 1)
                    scaled_width_mm = (scaled_width + padding) / mm
                    if col_widths[col_index] is None or col_widths[col_index] < scaled_width_mm:
                        col_widths[col_index] = scaled_width_mm
                    display_object = self.svg2rlg_from_node(svg,
                                                            width=scaled_width,
                                                            height=scaled_height,
                                                            units=units)
                else:
                    display_object = self.svg2rlg_from_node(svg)
            elif len(td_element) > 0 and td_element[0].tag[-5:] == 'ruler':
                ruler = td_element[0]
                units = ruler.attrib.get('data-units') if 'data-units' in ruler.attrib else 'mm'
                ratio = ruler.attrib.get('data-ratio')
                scaled_ruler = SVGScaledRuler().render(ratio=ratio, units=units)
                scaled_width = float(scaled_ruler.attrib.get('width'))
                scaled_height = float(scaled_ruler.attrib.get('height'))
                padding = self.get_padding_for_cell(styles,
                                                    start_col=col_count + offset,
                                                    start_row=row_count,
                                                    end_col=-col_count + offset + col_span - 1,
                                                    end_row=-row_count + row_span - 1)
                scaled_width_mm = (scaled_width + padding) / mm
                if col_widths[col_index] is None or col_widths[col_index] < scaled_width_mm:
                    col_widths[col_index] = scaled_width_mm
                display_object = self.svg2rlg_from_node(scaled_ruler,
                                                        width=scaled_width,
                                                        height=scaled_height,
                                                        units=units)
            elif len(td_element) > 0 and td_element[0].tag[-3:] == 'png':
                display_object = insert_image(td_element[0])
            elif len(td_element) > 0 and td_element[0].tag[-3:] == 'obj':
                display_object = self.get_object(element=td_element[0])
            elif len(td_element) > 0 and td_element[0].tag[-12:] == 'currency_qty':
                variable_name = td_element[0].get('variable')
                qty = int(td_element[0].get('qty'))

                if variable_name is not None:
                    symbol = ''
                    value = variables[variable_name]
                    if symbol == '':
                        symbol = variables.get(variable_name + '__symbol', '')
                else:
                    symbol = td_element[0].get('symbol', '')
                    if symbol == '':
                        symbol_from = td_element[0].get('symbol_from', '')
                        symbol = variables.get(symbol_from + '__symbol', '')
                    value = td_element[0].get('value')

                unit = (float(value) / qty) / 100.0

                display_str = '%s%s' % (symbol, intcomma_currency(unit, show_more_decimal_places=True))

                style = self.process_css_for_table_paragraph_style(styles, other_styles, row_count, col_count + offset)
                display_object = EnhancedParagraph(display_str, style, css_classes=self.styles)

            elif len(td_element) > 0 and td_element[0].tag[-8:] == 'currency':
                variable_name = td_element[0].get('variable')
                if is_header_or_footer:
                    variable_name = td_element[0].get('variable')
                    if variable_name is not None:
                        display_object = '%%(%s__currency)s' % variable_name
                    else:
                        value = int(td_element[0].get('value'))
                        number_string = "%.2f" % (float(value) / 100.0)
                        display_object = '%s' % (intcomma_currency(number_string))

                else:
                    if variable_name is not None:
                        symbol = ''
                        value = variables.get(variable_name)
                        if symbol == '':
                            symbol = variables.get(variable_name + '__symbol', '')
                    else:
                        symbol = td_element[0].get('symbol', '')
                        value = td_element[0].get('value')

                    add_to_variable_name = td_element[0].get('add_to')

                    if add_to_variable_name is not None:
                        if symbol == '':
                            symbol = variables.get(add_to_variable_name + '__symbol', '')

                        variables[add_to_variable_name] += float(value)
                        row_variables[add_to_variable_name] = variables.get(add_to_variable_name)
                        currency_variable = add_to_variable_name + '__currency'
                        if currency_variable in variables:
                            currency_value = symbol + intcomma_currency(
                                float(variables.get(add_to_variable_name)) / 100.0)

                            row_variables[currency_variable] = currency_value
                            variables[currency_variable] = currency_value
                    try:
                        number_string = "%.2f" % (float(value) / 100.0)
                        display_object = "%s%s" % (symbol, intcomma_currency(number_string))
                    except (ValueError, TypeError):
                        display_object = ''

            elif len(td_element) > 0 or user_html:
                if user_html:
                    xml = self.repair_user_html(td_element.text)
                    start_tag = '<%s' % td_element.tag
                    for attr, value in td_element.attrib.items():
                        start_tag += ' %s="%s"' % (attr, value)
                    start_tag += '>'
                    end_tag = '</%s>' % td_element.tag
                    xml = start_tag + xml + end_tag
                else:
                    xml = etree.tostring(td_element, pretty_print=False)

                overflow_gt_height = td_element.get('overflow_gt_height')
                overflow_gt_length = int(td_element.get('overflow_gt_length', 0))
                style = self.process_css_for_table_paragraph_style(css=styles,
                                                                   other_styles=other_styles,
                                                                   row_count=row_count,
                                                                   col_count=col_count + offset)

                if overflow_gt_height is not None:
                    first_row_fixed = self.first_row_height_set(tr_element=tr_element,
                                                                other_table_styles=other_table_styles,
                                                                other_styles=other_styles,
                                                                default_row_height=default_row_height)

                    row_col_widths = self.row_column_widths(tr_element=tr_element, col_widths=col_widths,
                                                            row_count=row_count, span=span,
                                                            hidden_columns=hidden_columns)

                    display_object, overflow_row_count = self.process_overflow_height(
                        td_element=td_element,
                        index=index,
                        overflow_gt_height=overflow_gt_height,
                        xml=xml,
                        style=style,
                        other_styles=other_styles,
                        col_widths=col_widths,
                        row_col_widths=row_col_widths,
                        table_width=table_width,
                        col_span=col_span,
                        styles=styles,
                        offset=offset,
                        col_count=col_count,
                        row_count=row_count,
                        row_span=row_span,
                        row_data=row_data,
                        overflow_rows=overflow_rows,
                        rows_variables=rows_variables,
                        held_cells=held_cells,
                        tr_element=tr_element,
                        first_row_fixed=first_row_fixed)

                    if overflow_row_count > 0:
                        overflow_elements.append(td_element)
                    most_overflow_rows = max(most_overflow_rows, overflow_row_count)

                elif overflow_gt_length:
                    out_xml, style, overflow_row_count = self.overflow_cell(td_element=td_element,
                                                                            xml=xml,
                                                                            overflow_gt_length=overflow_gt_length,
                                                                            styles=styles,
                                                                            style=style,
                                                                            other_styles=other_styles,
                                                                            offset=offset,
                                                                            col_count=col_count,
                                                                            row_count=row_count,
                                                                            col_span=col_span,
                                                                            row_span=row_span,
                                                                            row_data=row_data,
                                                                            overflow_rows=overflow_rows,
                                                                            rows_variables=rows_variables)
                    
                    if overflow_row_count > 0:
                        overflow_elements.append(td_element)
                    most_overflow_rows = max(most_overflow_rows, overflow_row_count)

                    display_object = EnhancedParagraph(out_xml, style, css_classes=self.styles)
                else:
                    display_object = EnhancedParagraph(xml, style, css_classes=self.styles)

            else:
                display_object = td_element.text
                if display_object is None:
                    display_object = ''

            hold_cell = td_element.get('hold_cell')
            if hold_cell is not None:
                held_cells[hold_cell] = {'display_object': display_object, 'index': index, 'colspan': col_span}
            row_data.append(display_object)

            width = self.set_column_width(td_element.get('width'))
            if width is not None:
                col_widths[col_index] = width

            if col_span > 1 or row_span > 1:
                for x in range(1, col_span):
                    row_data.append('')
                styles.append(('SPAN',
                               (col_count + offset, row_count),
                               (col_count + offset + col_span - 1, row_count + row_span - 1)))
                for x in range(1, overflow_row_count + 1):
                    styles.append(('SPAN',
                                   (col_count + offset, x + row_count),
                                   (col_count + offset + col_span - 1, x + row_count + row_span - 1)))

                if row_span > 1:
                    for r in range(1, row_span):
                        span['%d-%d' % (r + row_count + overflow_row_count, col_count + offset)] = col_span
                offset += col_span - 1
            col_count += 1

        data.append(row_data)

        row_height = self.get_row_height(other_table_styles, other_styles)
        if row_height is None:
            row_height = tr_element.get('row_height')
            if row_height is not None:
                row_height = float(row_height) * mm
            elif default_row_height is not None:
                row_height = default_row_height * mm

        row_heights.append(row_height)

        if overflow_rows:
            ignore_tr = tr_element.get('overflow_ignore', 'False') == 'True'
            for i, overflow_row in enumerate(overflow_rows):
                if i >= most_overflow_rows:
                    break
                if not ignore_tr:
                    self.process_css_for_table(tr_element, styles, other_styles,
                                               start_row=row_count + 1 + i, end_row=row_count + 1 + i,
                                               start_col=0, ignore_lines=True)
                if i < len(overflow_rows):
                    for td_element, start_col, end_col in overflow_ccs_elements:
                        if td_element in overflow_elements:
                            continue
                        self.process_css_for_table(td_element, styles, other_styles,
                                                   start_row=row_count + 1 + i, end_row=row_count + 1 + i,
                                                   start_col=start_col, end_col=end_col, ignore_lines=True)
                data.append(overflow_row)
                row_heights.append(OVERFLOW_ROW)

            self.process_css_for_table(tr_element, styles, other_styles,
                                       start_row=len(overflow_rows) + row_count, end_row=len(overflow_rows) + row_count,
                                       start_col=0,
                                       style_tag_name='overflow_bottom_style', class_tag_name='overflow_bottom_class')

        return max_row_span, most_overflow_rows

    def repair_user_html(self, html):
        parser = MyTDUserHtmlParser()
        parser.feed(html)
        while parser.stack:
            parser.repaired_html += f"</{parser.stack.pop()}>"
        return parser.repaired_html

    @staticmethod
    def set_column_width(col_width):
        if col_width is not None and col_width != '':
            if col_width[-1] == '%':
                width = ColumnWidthPercentage(float(col_width[:-1]))
            else:
                width = float(col_width)
            return width
        return None

    def row_column_widths(self, tr_element, col_widths, row_count, span, hidden_columns):
        """
        col_widths with the widths the row's cells set (their width attribute) put in. process_tr puts a cell's
        width in only once it has read the cell, so while a cell is read its own width, and those of the cells
        after it, are not there yet: in a table's first row, a cell with no other widths beside it would be
        measured at the table's full width. The cells' columns are found as process_tr finds them, past hidden
        cells and the rows spanning down into this one. A width a later row sets, or a picture's that widens its
        column, is not known yet. col_widths and hidden_columns are left as they are.
        """
        widths = list(col_widths)
        hidden = set(hidden_columns)
        index = -1
        col_count = 0
        offset = 0
        for td_element in tr_element:
            if td_element.tag != 'td':
                continue
            index += 1
            name = td_element.get('name')
            if (name is not None and name in hidden) or index in hidden:
                continue
            col_span = int(td_element.get('colspan', '1'))
            if (get_boolean_value(td_element.get('hidden_column')) or
                    not get_boolean_value(td_element.get('show_column'), default=True)):
                if name is not None:
                    hidden.add(name)
                else:
                    hidden.update(range(index, index + col_span))
                continue
            if td_element.get('hidden'):
                continue
            p_offset = span.get('%d-%d' % (row_count, col_count + offset), None)
            while p_offset is not None and p_offset > 0:
                offset += p_offset
                p_offset = span.get('%d-%d' % (row_count, col_count + offset), None)
            col_index = col_count + offset
            while len(widths) < col_index + col_span:
                widths.append(None)
            width = self.set_column_width(td_element.get('width'))
            if width is not None:
                widths[col_index] = width
            offset += col_span - 1
            col_count += 1
        return widths

    def first_row_height_set(self, tr_element, other_table_styles, other_styles, default_row_height):
        """
        Whether the first row a tr makes has a set height, read before its cells are, where process_tr reads it
        after: a row_height in the table's or the row's styles so far, the tr's row_height, or the table's
        default. A cell's style or class, or its overflow_middle or overflow_bottom ones, can add a row_height to
        the row's styles as the cells are read, and so can the overflow_top ones of an overflow_gt_length cell
        (overflow_cell); an overflow_gt_height cell's overflow_top ones never reach the row's styles. One that
        names a row_height counts, whether the cell is shown or overflows or not, which can only leave more rows
        whole.
        """
        if (self.get_row_height(other_table_styles, other_styles) is not None or
                tr_element.get('row_height') is not None or default_row_height is not None):
            return True
        for td_element in tr_element:
            if td_element.tag != 'td':
                continue
            prefixes = ['', 'overflow_middle_', 'overflow_bottom_']
            if td_element.get('overflow_gt_height') is None and int(td_element.get('overflow_gt_length', 0)):
                prefixes.append('overflow_top_')
            for prefix in prefixes:
                css = self.get_css_from_style_attribute(tag=td_element, style_tag_name=prefix + 'style',
                                                        class_tag_name=prefix + 'class')
                for declaration in css.split(';'):
                    # as convert_css_to_style reads it
                    if declaration.split(':')[0].lower().lstrip("\r\n ") == 'row_height':
                        return True
        return False

    @staticmethod
    def get_row_height(other_table_styles, other_styles):
        row_height = other_styles.get('ROW_HEIGHT')
        if row_height is None:
            row_height = other_table_styles.get('ROW_HEIGHT')

        if row_height is not None:
            row_height = row_height * mm

        return row_height

    def process_css_for_table(self, tag, styles, other_styles, start_col=0, start_row=0, end_col=-1, end_row=-1,
                              style_tag_name='style', class_tag_name='class', ignore_lines=False):

        css = self.get_css_from_style_attribute(tag=tag,
                                                style_tag_name=style_tag_name,
                                                class_tag_name=class_tag_name)
        if css == '':
            return

        self.convert_css_to_style(css, styles, other_styles, start_col, start_row, end_col, end_row, ignore_lines)

    @staticmethod
    def convert_css_to_style(css, styles, other_styles, start_col=0, start_row=0, end_col=-1, end_row=-1,
                             ignore_lines=False):
        font_size = 8
        start_tuple = (start_col, start_row)
        end_tuple = (end_col, end_row)
        styles_list = css.split(';')
        has_font_size_change = 'font_size' in css
        has_leading_change = 'leading' in css
        for style in styles_list:
            if style == '':
                continue
            style_type, style_detail = style.split(':')
            style_type = style_type.lower().lstrip("\r\n ")
            if isinstance(style_detail, str):
                style_detail = style_detail.lstrip()

            #TODO This could be extended to take a list of tags to ignore rather than just a boolean
            if ignore_lines and style_type in ['line_above', 'line_below']:
                continue

            if style_type in ('inner_grid',
                              'box',
                              'line_above',
                              'line_below',
                              'line_before',
                              'line_after'):
                details = style_detail.split(',')
                if len(details) > 3:

                    styles.append((style_type.replace("_", "").upper(),
                                   (0, int(float(details[2]))), (-1, float(details[3]),
                                                                 float(details[0]), HexColor(details[1]))))
                elif len(details) > 2:
                    styles.append((style_type.replace("_", "").upper(), (0, int(float(details[2]))), end_tuple,
                                   float(details[0]), HexColor(details[1])))

                elif len(details) > 1:
                    styles.append((style_type.replace("_", "").upper(), start_tuple, end_tuple,
                                   float(details[0]), HexColor(details[1])))
                else:
                    styles.append((style_type.replace("_", "").upper(), start_tuple, end_tuple,
                                   float(details[0]), black))
            elif style_type in ('text_color',
                                'background'):
                styles.append((style_type.replace("_", "").upper(), start_tuple, end_tuple, HexColor(style_detail)))
            elif style_type in ('valign',
                                'halign',
                                'align'):
                styles.append((style_type.replace("_", "").upper(), start_tuple, end_tuple, style_detail.upper()))
            elif style_type in ('font',
                                'face',
                                'font_name'):
                styles.append((style_type.replace("_", "").upper(), start_tuple, end_tuple, style_detail))

            elif style_type in ('left_padding',
                                'right_padding',
                                'bottom_padding',
                                'top_padding'):
                styles.append((style_type.replace("_", "").upper(), start_tuple, end_tuple, float(style_detail) * mm))

            elif style_type in ('leading',
                                'font_size',
                                'size'):
                styles.append((style_type.replace("_", "").upper(), start_tuple, end_tuple, int(style_detail)))
                if style_type in ['font_size', 'size']:
                    font_size = int(style_detail)
            elif style_type == 'row_height':
                other_styles[style_type.upper()] = int(style_detail)

            elif style_type in ('left_indent',
                                'right_indent',
                                'first_line_indent',
                                'bullet_indent',
                                ):
                other_styles[style_type.upper()] = float(style_detail) * mm
        
        if has_font_size_change and not has_leading_change:
            styles.append(('LEADING', start_tuple, end_tuple, font_size * 1.3))
    
    @staticmethod
    def get_padding_for_cell(styles, start_col=0, start_row=0, end_col=-1, end_row=-1):
        start_tuple = (start_col, start_row)
        padding = 0
        found_left = False
        found_right = False
        for style in styles:
            style_type = style[0]
            if style_type == 'LEFTPADDING' and start_tuple == style[1]:
                padding += style[3]
                found_left = True
            elif style_type == 'RIGHTPADDING' and start_tuple == style[1]:
                padding += style[3]
                found_right = True
        if found_left and found_right:
            return padding - 1
        if found_left or found_right:
            return padding + 6
        return 12

    def get_css_from_style_attribute(self, tag, style_tag_name='style', class_tag_name='class'):

        style_tag = tag.get(style_tag_name)
        class_tag = tag.get(class_tag_name)

        if style_tag is None and class_tag is None:
            return ''
        css = ''
        if class_tag is not None and self.styles.get(class_tag) is not None:
            css = self.styles.get(class_tag)
        if style_tag is not None:
            css += style_tag
        return css

    @staticmethod
    def process_css_for_table_paragraph_style(css, other_styles, row_count, col_count):
        paragraph_style = EnhancedParagraphStyle('paragraph_style')
        paragraph_style.process_css_for_table_paragraph_style(css, other_styles, row_count, col_count)
        return paragraph_style

    def process_paragraph_element(self, tag):

        css = self.get_css_from_style_attribute(tag)
        paragraph_style = EnhancedParagraphStyle('paragraph_style')
        paragraph_style.process_raw_css(css)
        xml = etree.tostring(tag)

        enhanced_paragraph = EnhancedParagraph(xml, paragraph_style, css_classes=self.styles)
        return enhanced_paragraph

    @staticmethod
    def get_alignment_details(main_styles):
        h_align = 'LEFT'
        v_align = 'TOP'

        for style in main_styles:
            if style[0].lower() == 'halign':
                h_align = style[3]
            if style[0].lower() == 'valign':
                v_align = style[3]
        return h_align, v_align

    @staticmethod
    def process_column_widths(col_widths, table_width):
        """
        Works out the final column widths for a table, ready for EnhancedTable.

        Note the unit boundary: everything is worked out in millimetres and only
        converted to points on the way out.
        :param col_widths: per column, either None (undefined), a ColumnWidthPercentage,
                           or a float in millimetres (as set_column_width returns)
        :param table_width: space available to the table, in MILLIMETRES - make_pdf
                            divides page_width by mm before it reaches here
        :return: list of widths in POINTS, normally adding up to table_width mm
                 (see the edge cases below for when they do not)

        Percentages are shares of whatever is left after the fixed columns, not of
        the whole table, so on a 200mm table [50mm, 70%] gives the second column
        105mm (70% of the remaining 150mm) rather than 140mm. Undefined columns
        then split whatever is left of the 100% between them, so [70%, None] on
        that table gives 140mm + 60mm.

        Worth knowing at the edges:
        - percentages totalling under 100 with no undefined column leave the table
          short - [70%] on its own fills only 140mm of a 200mm table
        - percentages totalling over 100 clamp undefined columns to zero rather
          than going negative, but the percentage columns themselves are still
          oversized, so the table overflows - [120%, None] gives 240mm + 0mm
        - fixed columns wider than the table clamp the remainder to zero, but are
          left oversized themselves, so the table still overflows
        - if every column is fixed the widths are used as-is and none of the above
          applies
        """
        new_col_widths = copy.copy(col_widths)
        undefined_count = 0
        defined_percentage = 0
        defined_space = 0

        for index, x in enumerate(new_col_widths, 0):
            if x is None:
                undefined_count += 1
            elif isinstance(x, ColumnWidthPercentage):
                defined_percentage += x.get_value()
            else:
                defined_space += x
                new_col_widths[index] = x * mm

        if undefined_count == 0 and defined_percentage == 0:
            return new_col_widths

        undefined_percentage = 0
        if undefined_count > 0:
            remaining_percentage = 100 - defined_percentage
            if remaining_percentage < 0:
                remaining_percentage = 0
            undefined_percentage = remaining_percentage / undefined_count

        available_space = table_width - defined_space
        if available_space < 0:
            available_space = 0

        percentage_amount = available_space / 100.0

        for index, x in enumerate(new_col_widths, 0):
            if x is None:
                value = undefined_percentage * percentage_amount
                new_col_widths[index] = value * mm
            elif isinstance(x, ColumnWidthPercentage):
                new_col_widths[index] = (x.get_value() * percentage_amount) * mm

        return new_col_widths

    def process_spacer_tag(self, element):

        css = self.get_css_from_style_attribute(element)
        css = css.replace('\r', '').replace('\n', '')
        height = 10
        styles_list = css.split(';')
        for style in styles_list:
            if style == '':
                continue
            style_type, style_detail = style.split(':')
            style_type = style_type.lower().lstrip("\r\n ")
            if style_type == 'height':
                height = float(style_detail)

        return Spacer(0, height * mm)

    @staticmethod
    def svg2rlg_from_node(node, width=None, height=None, units=None):
        if width is not None and height is not None and units is not None:
            svg_renderer = SvgScaledRenderer(path=None, width=width, height=height, units=units)
        else:
            svg_renderer = SvgRenderer(path=None)
        drawing = svg_renderer.render(node)
        return drawing

    @staticmethod
    def split_cell(xml, overflow_length, overflow_size):
        overflow_rows = []
        held_working_tags = []
        raw_parts = None
        offset = xml.find('>'.encode())
        m = re.search(r"<br\s?/>".encode(), xml[overflow_length + offset:])
        if m:
            pos = m.start() + overflow_length + offset
            span = m.span()
            match_len = span[1] - span[0]
            xml_parts = re.split(r"<br\s?/>".encode(), xml[pos + match_len:])
            next_xml = ''
            raw_parts = []
            # this makes the xml valid again after it has been split

            for xml_part in [xml[:pos]] + xml_parts:
                working_xml = next_xml.encode() + xml_part
                tags = re.findall(r'<[^<>]*>', working_xml.decode())
                next_xml = ''
                working_tags = []
                for tag in tags:
                    if tag[-2] == '/':
                        continue
                    m = re.search(r'\w+', tag)
                    tag_name = m.group(0)

                    if tag[1] == '/':
                        if len(working_tags) == 0:
                            break
                        elif tag_name == working_tags[-1][0]:
                            working_tags.pop()
                            if tag_name == 'td' and len(working_tags) == 0:
                                break
                    else:
                        working_tags.append((tag_name, tag))
                raw_parts.append(xml_part)

                held_working_tags.append(working_tags)
                for tag in reversed(working_tags):
                    working_xml += ('</' + tag[0] + '>').encode()
                overflow_rows.append(working_xml)
                for tag in working_tags:
                    next_xml += tag[1]
                
            return overflow_rows[0], overflow_rows[1:], raw_parts, held_working_tags, False
        else:
            if overflow_length == 0:
                overflow_length = overflow_size
            overflow_rows = []
            held_working_tags = []
            raw_parts = []
            
            def find_tags(s):
                return list(re.finditer(rb'</?(\w+)[^<>]*?>', s))
            
            def close_open_tags(stack):
                return b''.join([b'</%s>' % tag[0] for tag in reversed(stack)])
            
            def reopen_tags(stack):
                return b''.join([tag[1] for tag in stack])
            
            def find_safe_split(text, start, max_len):
                end = int(min(start + max_len, len(text)))

                chunk = text[start:end]
                
                # Avoid mid-tag
                lt = chunk.rfind(b'<')
                gt = chunk.rfind(b'>')
                if lt > gt:
                    end = start + lt  # Don't split in the middle of a tag
                else:
                    # Find last space or > within the chunk to avoid word split
                    safe = max(chunk.rfind(b' '), chunk.rfind(b'>'))
                    if safe != -1 and safe + start < end:
                        end = start + safe + 1  # +1 to keep the delimiter
                
                return end
            
            open_tags = []
            pos = 0
            
            while pos < len(xml):
                end = find_safe_split(xml, pos, overflow_length)
                if end == 0 and pos == 0:
                    overflow_length += 1
                    continue
                chunk = xml[pos:end]
                
                tags = find_tags(chunk)
                tag_stack = list(open_tags)
                
                for tag in tags:
                    full_tag = tag.group()
                    tag_name = tag.group(1)
                    if full_tag.startswith(b'</'):
                        if tag_name == open_tags[-1][0]:
                            open_tags.pop()
                            if tag_name == 'td' and len(open_tags) == 0:
                                break
                    elif not full_tag.endswith(b'/>'):
                        open_tags.append((tag_name, full_tag))
                
                if chunk != '\n':
                    raw_parts.append(chunk)
                held_working_tags.append(tag_stack)
                
                closing = close_open_tags(open_tags)
                reopening = reopen_tags(tag_stack)
                full_chunk = reopening + chunk + closing
                if chunk != '\n':
                    overflow_rows.append(full_chunk)
                pos = end
            
            return overflow_rows[0], overflow_rows[1:], raw_parts, held_working_tags, True

    def overflow_cell(self, td_element, xml, overflow_gt_length, styles, style, other_styles,
                      offset, col_count, row_count, col_span,
                      row_span, row_data, overflow_rows, rows_variables):
        text = re.sub('<.*?>', '', str(xml))
        if len(text) > overflow_gt_length:
            overflow_length = int(td_element.get('overflow_length', 0))
            xml, overflow_rows_xml, _, _, _ = self.split_cell(xml, overflow_length, overflow_gt_length)

            if overflow_rows_xml:
                self.process_css_for_table(tag=td_element,
                                           styles=styles,
                                           other_styles=other_styles,
                                           start_col=col_count + offset,
                                           start_row=row_count,
                                           end_col=col_count + offset + col_span - 1,
                                           end_row=row_count + row_span - 1,
                                           style_tag_name='overflow_top_style',
                                           class_tag_name='overflow_top_class')

                self.process_over_flow_xml(overflow_rows_xml=overflow_rows_xml,
                                           overflow_rows=overflow_rows,
                                           rows_variables=rows_variables,
                                           td_element=td_element,
                                           styles=styles,
                                           other_styles=other_styles,
                                           row_count=row_count,
                                           col_count=col_count,
                                           row_span=row_span,
                                           col_span=col_span,
                                           row_data=row_data,
                                           offset=offset)

                style = self.process_css_for_table_paragraph_style(styles, other_styles, row_count, col_count + offset)
        return xml, style, len(overflow_rows)

    def get_doc_type(self):
        entity_string = ''
        for entity in self.entities:
            entity_string += u'<!ENTITY %s \'%s\'>' % (entity[0], entity[1])
        xml = """<!DOCTYPE root SYSTEM "print_engine" [%s]>""" % entity_string
        return xml

    @staticmethod
    def get_overflow_overflow_gt_height(raw_overflow_gt_height, held_cells, widths):
        if raw_overflow_gt_height.startswith('#'):
            held_cell_data = held_cells.get(raw_overflow_gt_height[1:])
            display_object = held_cell_data['display_object']
            index = held_cell_data['index']
            col_span = held_cell_data['colspan']
            avail_width = sum(widths[index:index + col_span])

            if isinstance(display_object, EnhancedParagraph):
                return display_object.calc_text_height(avail_width=avail_width)
            elif isinstance(display_object, Table):
                _, h = display_object.wrap(0, 0)
                return h
            else:
                return 5 * mm
        else:
            return float(raw_overflow_gt_height) * mm

    @classmethod
    def cell_padding(cls, commands, col, row, column_count):
        """
        The padding ReportLab gives the cell at (col, row) under these table style commands, as (left and right
        together, top and bottom together): see cell_text_values.
        """
        return cls.cell_text_values(commands, col, row, column_count)[0]

    @staticmethod
    def cell_text_values(commands, col, row, column_count):
        """
        What ReportLab sizes the cell at (col, row) by under these table style commands: its padding, as (left
        and right together, top and bottom together), and the leading and font size it gives text. The last
        command covering a value wins, and where none does ReportLab's own: 6 points a side and 3 above and
        below, a leading of 12 and a size of 10. An end row of -1 runs on to the table's last row, which is never
        above this one; a start row counted from the end cannot be placed yet, so it is passed over.
        """
        values = {'LEFTPADDING': 6, 'RIGHTPADDING': 6, 'TOPPADDING': 3, 'BOTTOMPADDING': 3, 'LEADING': 12,
                  'FONTSIZE': 10}
        for command in commands:
            op = 'FONTSIZE' if command[0] in ('SIZE', 'FONTSIZE') else command[0]
            if op not in values and op != 'FONT':
                continue
            (start_col, start_row), (end_col, end_row) = command[1], command[2]
            if start_row < 0:
                continue
            start_col, end_col = (column + column_count if column < 0 else column for column in (start_col, end_col))
            if not (start_col <= col <= end_col and start_row <= row and (end_row < 0 or row <= end_row)):
                continue
            if op != 'FONT':
                values[op] = command[3]
            elif len(command) > 4:
                # ReportLab's FONT: a name, then a size, and a leading that is otherwise 1.2 times the size.
                values['FONTSIZE'] = command[4]
                values['LEADING'] = command[5] if len(command) > 5 else command[4] * 1.2
        return ((values['LEFTPADDING'] + values['RIGHTPADDING'], values['TOPPADDING'] + values['BOTTOMPADDING']),
                values['LEADING'], values['FONTSIZE'])

    def overflow_cell_paddings(self, styles, tr_element, td_element, start_col, end_col, row_count, column_count):
        """
        The padding, as cell_padding gives it, that a cell split into overflow rows has in each of them, by the
        row's place: 'whole', the cell left in one row, under the styles so far; 'first', its first row, with
        its overflow_top class; and 'middle' and 'bottom', the rows after, under the cell's own styles and its
        overflow_middle or overflow_bottom class, then its row's unless overflow_ignore, in the order process_tr
        and process_over_flow_xml give them.
        """
        paddings = {'whole': self.cell_padding(styles, start_col, row_count, column_count)}
        first = list(styles)
        self.process_css_for_table(tag=td_element, styles=first, other_styles={}, start_col=start_col,
                                   start_row=row_count, end_col=end_col, end_row=row_count,
                                   style_tag_name='overflow_top_style', class_tag_name='overflow_top_class')
        paddings['first'] = self.cell_padding(first, start_col, row_count, column_count)
        next_row = row_count + 1
        for position in ('middle', 'bottom'):
            later = list(styles)
            self.process_css_for_table(tag=td_element, styles=later, other_styles={}, start_col=start_col,
                                       start_row=next_row, end_col=end_col, end_row=next_row)
            self.process_css_for_table(tag=td_element, styles=later, other_styles={}, start_col=start_col,
                                       start_row=next_row, end_col=end_col, end_row=next_row,
                                       style_tag_name='overflow_%s_style' % position,
                                       class_tag_name='overflow_%s_class' % position)
            if tr_element is not None and tr_element.get('overflow_ignore', 'False') != 'True':
                self.process_css_for_table(tr_element, later, {}, start_row=next_row, end_row=next_row,
                                           start_col=0, ignore_lines=True)
            paddings[position] = self.cell_padding(later, start_col, next_row, column_count)
        return paddings

    def split_part_into_lines(self, raw_part, open_tags, style, width):
        """
        One piece of a cell's XML (a part of split_cell's, between two <br/>s) cut where ReportLab wraps it at
        this width, a line apiece: ReportLab breaks the whole piece into its lines once, and each line's printed
        characters are counted off the piece's. A line ends after the spaces that follow its last word, or, where
        ReportLab split a word wider than a line, within the word. Returns (row_xml, raw_part, open_tags) for each
        line, in split_cell's form: open_tags are those still open at its end, and row_xml reopens those open at
        its start and closes its own. None where the lines cannot be matched to the piece's characters, as with
        an entity for a space: the piece is then left whole.
        """
        text = raw_part.decode()
        stack = list(open_tags)
        stacks = {0: tuple(stack)}
        # The end of each character or entity printed, and of each run of spaces after one (where a line may
        # break) with the end of the character before it.
        char_ends = []
        word_ends = []
        word_content_ends = []
        closed = False
        for match in PIECE_TOKENS.finditer(text):
            token = match.group(0)
            if token.startswith('<') and token.endswith('>') and len(token) > 2:
                # the open tags, kept as split_cell keeps them
                if token[-2] != '/' and not closed:
                    tag_name = re.search(r'\w+', token).group(0)
                    if token[1] == '/':
                        if not stack:
                            closed = True
                        elif tag_name == stack[-1][0]:
                            stack.pop()
                            if tag_name == 'td' and not stack:
                                closed = True
                    else:
                        stack.append((tag_name, token))
            elif token[0] in WHITESPACE:
                if char_ends:
                    word_ends.append(match.end())
                    word_content_ends.append(char_ends[-1])
            else:
                char_ends.append(match.end())
            stacks[match.end()] = tuple(stack)

        def line_xml(start, end):
            reopen = ''.join(tag for _, tag in stacks[start])
            close = ''.join('</%s>' % name for name, _ in reversed(stacks[end]))
            return (reopen + text[start:end] + close).encode()

        # Every line as the piece's first: each is a row of its own.
        paragraph = EnhancedParagraph(line_xml(0, len(text)), style, css_classes=self.styles)
        widths = [width - style.leftIndent - style.firstLineIndent - style.rightIndent]
        if style.wordWrap == 'CJK':
            lines = paragraph.breakLinesCJK(widths).lines
        else:
            lines = paragraph.breakLines(widths).lines
        counts = []
        for line in lines:
            if isinstance(line, tuple):
                line_text = ''.join(line[1])
            else:
                line_text = ''.join(getattr(word, 'text', '') for word in line.words)
            counts.append(sum(1 for character in line_text if character not in WHITESPACE))
        if sum(counts) != len(char_ends):
            return None

        cuts = []
        printed = 0
        for count in counts[:-1]:
            if not count:
                continue
            printed += count
            end = char_ends[printed - 1]
            word = bisect.bisect_right(word_content_ends, end) - 1
            if word >= 0 and word_content_ends[word] == end:
                end = word_ends[word]
            cuts.append(end)
        cuts.append(len(text))

        result = []
        start = 0
        for end in cuts:
            result.append((line_xml(start, end), text[start:end].encode(), list(stacks[end])))
            start = end
        return result

    def gather_first_row(self, parts, raw_parts, held_working_tags, style, avail_width, overflow_gt_height,
                         alt_method):
        """
        The cell's first row as process_overflow_height lays it out: split_cell's pieces, in order, until their
        heights at the column's width pass overflow_gt_height. Returns its XML, how many of the pieces it holds,
        and whether it breaks off with a tag still open, as it does wherever the cell goes on past it.
        """
        working_height = 0
        working_xml = b''
        found_break = False
        overflow_row_offset = 0
        for overflow_row_offset, (row_xml, raw_part, working_tags) in\
                enumerate(zip(parts, raw_parts, held_working_tags), 1):
            if not alt_method:
                working_xml += raw_part + '<br/>'.encode('utf_8')
                if raw_part == b'\n':
                    row_xml = row_xml.replace(b'\n', b'M')
            else:
                working_xml += row_xml

            p = EnhancedParagraph(row_xml, style, css_classes=self.styles)
            height = p.calc_text_height(avail_width=avail_width)
            working_height += height
            if working_height > overflow_gt_height:
                for tag in reversed(working_tags):
                    if not alt_method:
                        working_xml += ('</' + tag[0] + '>').encode()
                    found_break = True
                break
        return working_xml, overflow_row_offset, found_break

    def overflow_row_styles(self, td_element, styles, other_styles, start_col, end_col, row_count, row_span,
                            rows_xml):
        """
        The paragraph style of each of a cell's rows after its first, holding these pieces, as
        process_over_flow_xml gives them: the cell's own styles and its overflow_middle class, or for a row
        holding the last piece its overflow_bottom class, added in turn to what the rows before added. Worked out
        on copies, so styles and other_styles are left as they are.
        """
        first_row = row_count + 1

        def may_cover(command):
            """Whether a table style command can cover the cell's column in these rows, as a paragraph style reads
            it (EnhancedParagraphStyle.is_valid_css_row)."""
            if len(command) < 4:
                return False
            (start_column, start_row), (end_column, end_row) = command[1][:2], command[2][:2]
            if not all(isinstance(value, (int, float)) for value in (start_column, start_row, end_column, end_row)):
                return False
            if (start_column, start_row, end_column, end_row) == (0, 0, -1, -1):
                return True
            return end_row >= first_row and ((start_column == 0 and end_column == -1) or
                                             start_column <= start_col <= end_column)

        # Only those are read again, with each row's own added to them.
        commands = [command for command in styles if may_cover(command)]
        other_styles = dict(other_styles)
        row_styles = []
        for offset, row_xml in enumerate(rows_xml):
            position = 'bottom' if row_xml == rows_xml[-1] else 'middle'
            row = first_row + offset
            for names in (('style', 'class'), ('overflow_%s_style' % position, 'overflow_%s_class' % position)):
                self.process_css_for_table(tag=td_element, styles=commands, other_styles=other_styles,
                                           start_col=start_col, start_row=row, end_col=end_col,
                                           end_row=row + row_span - 1, style_tag_name=names[0],
                                           class_tag_name=names[1])
            row_styles.append(self.process_css_for_table_paragraph_style(css=commands, other_styles=other_styles,
                                                                         row_count=row, col_count=start_col))
        return row_styles

    def least_row_height(self, xml, style, column_width, paddings):
        """
        The least a row holding this XML in a cell of this width can be, in points, with any of these paddings:
        its text at the widest the cell leaves it, and the least padding above and below.
        """
        widest = column_width - min(horizontal for horizontal, _ in paddings)
        least = min(vertical for _, vertical in paddings)
        return EnhancedParagraph(xml, style, css_classes=self.styles).calc_text_height(avail_width=widest) + least

    def overflow_pieces_to_cut(self, cell_xml, parts, raw_parts, held_working_tags, style, later_styles,
                               avail_width, column_width, overflow_gt_height, paddings, room, first_row_fixed):
        """
        Which of split_cell's pieces to cut into their lines, by index, with the paragraph style each piece is
        in. split_cell cuts a cell at its <br/>s so that a page can break between the pieces, but a piece with
        no <br/> in it is never cut, and a row it leaves taller than the room a row has on any page
        (overflow_row_room) can never be laid out: the whole document fails. A piece that leaves such a row is
        cut, and only one: the first row's, the piece that takes it past overflow_gt_height; a later row's, the
        piece that is the row. Each row is measured at the least it can print (least_row_height), in its own
        paragraph style, in the columns the cell lands in, column_width wide, so a row that could print is never
        cut. Which pieces are in the first row is found at avail_width, as process_overflow_height finds it.
        The first row's piece is left whole where that row's height is set (first_row_fixed), and the later
        rows are each sized by what they hold. later_styles(rows_xml) gives the later rows' styles
        (overflow_row_styles).
        """
        working_xml, in_first_row, found_break = self.gather_first_row(
            parts=parts, raw_parts=raw_parts, held_working_tags=held_working_tags, style=style,
            avail_width=avail_width, overflow_gt_height=overflow_gt_height, alt_method=False)
        if not found_break or in_first_row == len(parts):
            # the cell is left in one row, whole
            piece_styles = [style] * len(parts)
            if first_row_fixed:
                return set(), piece_styles
            whole = self.least_row_height(cell_xml, style, column_width, [paddings['whole']])
            return ({in_first_row - 1} if whole > room else set()), piece_styles
        piece_styles = [style] * in_first_row + later_styles(parts[in_first_row:])

        every = list(paddings.values())
        narrowest = column_width - max(horizontal for horizontal, _ in every)
        most = max(vertical for _, vertical in every)
        # A row holds no more than the whole cell, plus the <br/> the first row ends with, in any of the styles.
        distinct = {}
        for piece_style in piece_styles:
            distinct.setdefault(tuple(sorted((key, repr(value)) for key, value in vars(piece_style).items()
                                             if key != 'name')), piece_style)
        if all(EnhancedParagraph(cell_xml, piece_style, css_classes=self.styles).calc_text_height(
                avail_width=narrowest) + piece_style.leading + most <= room for piece_style in distinct.values()):
            return set(), piece_styles

        cuts = set()
        if not first_row_fixed and self.least_row_height(working_xml, style, column_width,
                                                         [paddings['first']]) > room:
            cuts.add(in_first_row - 1)
        for index in range(in_first_row, len(parts)):
            position = 'bottom' if index == len(parts) - 1 else 'middle'
            if self.least_row_height(parts[index], piece_styles[index], column_width, [paddings[position]]) > room:
                cuts.add(index)
        return cuts, piece_styles

    def cut_pieces_into_lines(self, parts, raw_parts, held_working_tags, cuts, piece_styles, line_width):
        """
        split_cell's pieces with each of those cut (by index) in its lines, as split_part_into_lines cuts it in
        the style of the row it is in.
        """
        new_parts, new_raw_parts, new_working_tags = [], [], []
        open_tags = []
        for index, (part, raw_part, working_tags) in enumerate(zip(parts, raw_parts, held_working_tags)):
            lines = None
            if index in cuts:
                lines = self.split_part_into_lines(raw_part=raw_part, open_tags=open_tags,
                                                   style=piece_styles[index], width=line_width)
            if lines:
                for line_part, line_raw_part, line_open_tags in lines:
                    new_parts.append(line_part)
                    new_raw_parts.append(line_raw_part)
                    new_working_tags.append(line_open_tags)
            else:
                new_parts.append(part)
                new_raw_parts.append(raw_part)
                new_working_tags.append(working_tags)
            open_tags = working_tags
        return new_parts[0], new_parts[1:], new_raw_parts, new_working_tags

    def process_overflow_height(self, td_element, index, overflow_gt_height, xml, style, other_styles,
                                col_widths, table_width, col_span,
                                styles, offset, col_count, row_count, row_span, row_data, overflow_rows,
                                rows_variables, held_cells, tr_element=None, first_row_fixed=False,
                                row_col_widths=None):
        widths = self.process_column_widths(col_widths, table_width)
        overflow_gt_height = self.get_overflow_overflow_gt_height(raw_overflow_gt_height=overflow_gt_height,
                                                                  held_cells=held_cells,
                                                                  widths=widths)

        avail_width = sum(widths[index:index+col_span])
        display_object = EnhancedParagraph(xml, style, css_classes=self.styles)
        height = display_object.calc_text_height(avail_width=avail_width)

        if height <= overflow_gt_height:
            return display_object, 0

        if not isinstance(xml, bytes):
            xml = xml.encode()
        cell_xml = xml

        xml, overflow_rows_xml, raw_parts, held_working_tags, alt_method = self.split_cell(
            xml=xml, overflow_length=0, overflow_size=overflow_gt_height)

        room = None if alt_method else self.overflow_row_room()
        if room is not None:
            # The width of the columns the cell lands in, with the widths its row's cells set
            # (row_column_widths). avail_width is measured from its place among its row's cells, which a span
            # before it in the row moves, without them, and is kept for the first row, as it always was.
            row_widths = widths if row_col_widths is None else self.process_column_widths(row_col_widths,
                                                                                          table_width)
            column_width = sum(row_widths[col_count + offset:col_count + offset + col_span])
            paddings = self.overflow_cell_paddings(styles=styles, tr_element=tr_element, td_element=td_element,
                                                   start_col=col_count + offset,
                                                   end_col=col_count + offset + col_span - 1,
                                                   row_count=row_count, column_count=len(row_widths))
            parts = [xml] + overflow_rows_xml

            def later_styles(rows_xml):
                return self.overflow_row_styles(td_element=td_element, styles=styles, other_styles=other_styles,
                                                start_col=col_count + offset,
                                                end_col=col_count + offset + col_span - 1,
                                                row_count=row_count, row_span=row_span, rows_xml=rows_xml)

            # A row of a set height is that height whatever it holds, so cutting the first row's piece could only
            # change how it looks; the rows after are each sized by what they hold.
            cuts, piece_styles = self.overflow_pieces_to_cut(
                cell_xml=cell_xml, parts=parts, raw_parts=raw_parts, held_working_tags=held_working_tags,
                style=style, later_styles=later_styles, avail_width=avail_width, column_width=column_width,
                overflow_gt_height=overflow_gt_height, paddings=paddings, room=room, first_row_fixed=first_row_fixed)
            if cuts:
                # Cut where the lines wrap in the narrowest of the cell's rows, so none wraps again where it lands.
                line_width = column_width - max(paddings[position][0] for position in ('first', 'middle', 'bottom'))
                xml, overflow_rows_xml, raw_parts, held_working_tags = self.cut_pieces_into_lines(
                    parts=parts, raw_parts=raw_parts, held_working_tags=held_working_tags, cuts=cuts,
                    piece_styles=piece_styles, line_width=line_width)

        working_xml, overflow_row_offset, found_break = self.gather_first_row(
            parts=[xml] + overflow_rows_xml, raw_parts=raw_parts, held_working_tags=held_working_tags,
            style=style, avail_width=avail_width, overflow_gt_height=overflow_gt_height, alt_method=alt_method)
        overflow_len = len(overflow_rows_xml[overflow_row_offset-1:])
        if not found_break or overflow_len == 0:
            return display_object, 0

        display_object = EnhancedParagraph(working_xml, style, css_classes=self.styles)

        self.process_css_for_table(tag=td_element,
                                   styles=styles,
                                   other_styles={},
                                   start_col=col_count + offset,
                                   start_row=row_count,
                                   end_col=col_count + offset + col_span - 1,
                                   end_row=row_count + row_span - 1,
                                   style_tag_name='overflow_top_style',
                                   class_tag_name='overflow_top_class')

        over_flow_len = self.process_over_flow_xml(overflow_rows_xml=overflow_rows_xml[overflow_row_offset - 1:],
                                                   overflow_rows=overflow_rows,
                                                   rows_variables=rows_variables,
                                                   td_element=td_element,
                                                   styles=styles,
                                                   other_styles=other_styles,
                                                   row_count=row_count,
                                                   col_count=col_count,
                                                   row_span=row_span,
                                                   col_span=col_span,
                                                   row_data=row_data,
                                                   offset=offset)
        return display_object, over_flow_len

    def process_over_flow_xml(self, overflow_rows_xml, overflow_rows, rows_variables,
                              td_element, styles, other_styles, row_count, col_count,
                              row_span, col_span, row_data, offset):

        append = True if overflow_rows else False
        for overflow_row_offset, row_xml in enumerate(overflow_rows_xml, 1):
            if row_xml == overflow_rows_xml[-1]:
                style_tag_name = 'bottom'
            else:
                style_tag_name = 'middle'

            self.process_css_for_table(tag=td_element,
                                       styles=styles,
                                       other_styles=other_styles,
                                       start_col=col_count + offset,
                                       start_row=row_count + overflow_row_offset,
                                       end_col=col_count + offset + col_span - 1,
                                       end_row=row_count + overflow_row_offset + row_span - 1)
            self.process_css_for_table(tag=td_element,
                                       styles=styles,
                                       other_styles=other_styles,
                                       start_col=col_count + offset,
                                       start_row=row_count + overflow_row_offset,
                                       end_col=col_count + offset + col_span - 1,
                                       end_row=row_count + overflow_row_offset + row_span - 1,
                                       style_tag_name='overflow_%s_style' % style_tag_name,
                                       class_tag_name='overflow_%s_class' % style_tag_name)
            style = self.process_css_for_table_paragraph_style(
                css=styles,
                other_styles=other_styles,
                row_count=row_count + overflow_row_offset,
                col_count=col_count + offset)
            overflow_object = EnhancedParagraph(row_xml, style, css_classes=self.styles)
            if append and overflow_row_offset <= len(overflow_rows):
                # A row an earlier cell of this row made: this cell's piece goes in its own column, past the
                # empty cells of any columns between.
                overflow_row = overflow_rows[overflow_row_offset - 1]
                overflow_row.extend('' for _ in range(len(row_data) - len(overflow_row)))
                # noinspection PyTypeChecker
                overflow_row.append(overflow_object)
            else:
                # A row of its own, after any the cells before made: it has its row's variables, once.
                overflow_row = ['' for _ in range(len(row_data))]
                # noinspection PyTypeChecker
                overflow_row.append(overflow_object)
                overflow_rows.append(overflow_row)
                rows_variables.append(rows_variables[-1])

        return len(overflow_rows_xml)

    def update_status(self, message):
        if self.status_method is not None:
            self.status_method(message)

    def process_pagers(self, element, page_width, page_height):
        pagers_children = element.getchildren()
        for pagers_child in pagers_children:
            if pagers_child.tag == 'pager':
                pager_children = pagers_child.getchildren()

                display_objects = []

                for pager_child in pager_children:
                    if pager_child.tag == 'table':
                        table = self.process_table(table=pager_child,
                                                   table_width=page_width,
                                                   page_height=page_height,
                                                   page_width=page_width,
                                                   top_border=0,
                                                   bottom_border=0
                                                   )
                        display_objects.append(table)


                pager = {'pos_x': float(pagers_child.get('pos_x', 0)),
                         'pos_y': float(pagers_child.get('pos_y', 0)),
                         'pos_y_ref': pagers_child.get('pos_y_ref', 'top'),
                         'display_objects': display_objects}
                self.pager_blocks.append(pager)
