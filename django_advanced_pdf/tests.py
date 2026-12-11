import contextlib
import io
import os
import pathlib
import re
import signal
import threading
import unittest
import unittest.mock
from pathlib import Path
import fitz
from lxml import etree
from reportlab.lib import colors
from reportlab.lib.units import mm
from reportlab.platypus import (BaseDocTemplate, Frame, PageBreak, PageTemplate, SimpleDocTemplate, TableStyle, Table,
                                Image as RLImage)
from reportlab.platypus.doctemplate import LayoutError

from django_advanced_pdf.engine.enhanced_table.enhanced_tables import (EnhancedTable, KEEP_TYPE_END, KEEP_TYPE_NA,
                                                                     KEEP_TYPE_START)
from django_advanced_pdf.engine.report_xml import ReportXML
from django_advanced_pdf.engine.utils import ColumnWidthPercentage
from django_advanced_pdf.pagers.base import BasePager
from PIL import ImageChops, Image


class PDFTests(unittest.TestCase):

    def setUp(self):
        pass

    @staticmethod
    def get_test_folder():
        return Path(Path(__file__).resolve().parent, 'test_data')

    def run_report(self, name, object_lookup=None):
        test_folder = self.get_test_folder()
        temp_folder = Path(test_folder, 'temp', name)

        pathlib.Path(temp_folder).mkdir(parents=True, exist_ok=True)

        png_files = list(temp_folder.glob("*.png"))

        # Delete each PNG file
        for png_file in png_files:
            png_file.unlink()

        with open(Path(test_folder, 'reports', f'{name}.xml')) as f:
            xml = f.read()

        report_xml = ReportXML(test_mode=True, object_lookup=object_lookup)
        result = report_xml.load_xml_and_make_pdf(xml=xml)
        matrix = fitz.Matrix(300 / 72, 300 / 72)

        with fitz.open("pdf", result) as doc:
            for page_number, page in enumerate(doc, 1):
                output_file = Path(temp_folder, f'{page_number}.png')

                pix = page.get_pixmap(matrix=matrix)
                pix.pil_save(output_file, format="PNG", dpi=(300, 300))

            page_count = len(doc)

            with open(Path(temp_folder, 'page_count.txt'), 'w') as w:
                w.write(str(page_count))

        self.check_report(name=name, new_page_count=page_count)

    def check_report(self, name, new_page_count):
        test_folder = self.get_test_folder()
        temp_folder = Path(test_folder, 'temp', name)
        held_folder = Path(test_folder, 'held', name)

        with open(Path(held_folder, 'page_count.txt'), 'r') as f:
            self.assertEqual(int(f.read()), new_page_count, msg='Pages count not equal')

        for page_number in range(1, new_page_count+1):

            # Load the two images
            image1 = Image.open(Path(held_folder, f'{page_number}.png'))
            image2 = Image.open(Path(temp_folder, f'{page_number}.png'))

            # Check if the images are the same
            if ImageChops.difference(image1, image2).getbbox() is not None:

                # Create a new image showing the difference
                diff_image = ImageChops.difference(image1, image2)
                # Save the difference image

                error_folder = Path(test_folder, 'errors')
                pathlib.Path(error_folder).mkdir(parents=True, exist_ok=True)

                diff_image.save(Path(error_folder, f'{name}.png'))
                self.assertTrue(False, f'Page {page_number} is different')

    def test_keep_with_next(self):
        self.run_report(name='keep_with_next')

    def test_basic(self):
        self.run_report(name='basic')

    def test_change_header(self):
        self.run_report(name='change_header')

    def test_border(self):
        self.run_report(name='border')

    def test_background_colour(self):
        self.run_report(name='background_colour')

    def test_abs2(self):
        self.run_report(name='abs2')

    def test_abs3(self):
        self.run_report(name='abs3')

    def test_overflow_gt_height(self):
        self.run_report(name='overflow_gt_height', object_lookup=self.get_sample_objects())

    def test_overflow_gt_height_spaces(self):
        self.run_report(name='overflow_gt_height_spaces')

    def test_hidden(self):
        self.run_report(name='hidden')

    def test_estimate(self):
        self.run_report(name='estimate')

    def test_cdata_user_html(self):
        self.run_report(name='cdata_user_html')

    def test_label(self):
        self.run_report(name='label', object_lookup=self.get_sample_objects())

    @staticmethod
    def column_widths(table_xml, table_width=180 * mm):
        """
        Build a single table and return the column widths it ends up with.  _argW is where
        reportlab keeps the colWidths it was handed, and is the only way to see the column
        geometry without falling back on comparing rendered pixels.
        """
        report_xml = ReportXML(test_mode=True)
        table = report_xml.process_table(etree.fromstring(table_xml), table_width)
        return table._argW

    def test_cell_width_under_rowspan(self):
        """
        A width on a td belongs to the column the cell is actually placed in.  A rowspan
        started in an earlier row pushes the cell along, and the width has to follow it.
        """
        with_rowspan = self.column_widths("""
            <table>
                <tr><td rowspan="2">a</td><td>b</td><td>c</td></tr>
                <tr><td width="80">d</td><td>e</td></tr>
            </table>""")

        # the same grid, with the cell written out in full instead of covered by the rowspan
        without_rowspan = self.column_widths("""
            <table>
                <tr><td>a</td><td>b</td><td>c</td></tr>
                <tr><td>a2</td><td width="80">d</td><td>e</td></tr>
            </table>""")

        self.assertEqual(without_rowspan, with_rowspan,
                         msg='rowspan moved the column width onto the wrong column')
        self.assertEqual(80 * mm, with_rowspan[1], msg='width did not land on column 1')

    def test_cell_width_after_colspan(self):
        """A colspan earlier in the same row pushes later cells along in the same way."""
        widths = self.column_widths("""
            <table>
                <tr><td colspan="2">a</td><td width="60">b</td><td>c</td></tr>
                <tr><td>1</td><td>2</td><td>3</td><td>4</td></tr>
            </table>""")

        self.assertEqual(4, len(widths), msg='table should be four columns wide')
        self.assertEqual(60 * mm, widths[2], msg='width did not land on column 2')

    def test_svg_width_under_rowspan(self):
        """
        A ratio scaled svg sizes the column it sits in off its own scaled width, so that
        column has to be the one the cell is placed in once a rowspan has pushed it along.
        """
        svg = ('<svg data-ratio="1:1" data-units="mm" width="50" height="50">'
               '<rect width="50" height="50"/></svg>')

        with_rowspan = self.column_widths(f"""
            <table>
                <tr><td rowspan="2">a</td><td>b</td></tr>
                <tr><td>{svg}</td></tr>
            </table>""")

        # the same grid, with the cell written out in full instead of covered by the rowspan
        without_rowspan = self.column_widths(f"""
            <table>
                <tr><td>a</td><td>b</td></tr>
                <tr><td>a2</td><td>{svg}</td></tr>
            </table>""")

        self.assertEqual(without_rowspan, with_rowspan,
                         msg='rowspan moved the svg width onto the wrong column')
        self.assertLess(with_rowspan[1], with_rowspan[0],
                        msg='column 1 was not sized from the svg')

    def test_ruler_width_after_colspan(self):
        """A ruler sizes its column the same way, and a colspan pushes it along the same way."""
        ruler = '<ruler data-ratio="1:10"/>'

        after_colspan = self.column_widths(f"""
            <table>
                <tr><td colspan="2">a</td><td>{ruler}</td></tr>
            </table>""")

        # the same grid, with the colspan written out as two separate cells
        without_colspan = self.column_widths(f"""
            <table>
                <tr><td>a</td><td>a2</td><td>{ruler}</td></tr>
            </table>""")

        self.assertEqual(without_colspan, after_colspan,
                         msg='colspan moved the ruler width onto the wrong column')
        self.assertLess(after_colspan[2], after_colspan[0],
                        msg='column 2 was not sized from the ruler')

    def test_spanned_columns_get_their_own_width(self):
        """
        Columns only ever reached by a colspan still need a width of their own.  When they are
        missing reportlab quietly pads the list out with copies of the last width, which is how
        cells sitting in those columns end up pushed off the edge of the table.
        """
        widths = self.column_widths("""
            <table>
                <tr><td width="20">a</td><td width="100">b</td></tr>
                <tr><td colspan="4">wide</td></tr>
            </table>""")

        self.assertEqual(4, len(widths), msg='spanned columns missing from the column widths')
        self.assertEqual(20 * mm, widths[0])
        self.assertEqual(100 * mm, widths[1])
        self.assertEqual(widths[2], widths[3], msg='both spanned columns should share what is left')
        self.assertNotEqual(widths[1], widths[2],
                            msg='spanned columns just repeated the last explicit width')

    def test_header_wider_than_body_does_not_narrow_it(self):
        """
        Header and footer rows share the body's col_widths list but are laid out as their own
        data.  One reaching further across than the body must not take a share of the width
        away from the columns the body actually has.
        """
        body = '<tr><td>a</td><td>b</td></tr>'
        on_its_own = self.column_widths(f'<table>{body}</table>')

        with_wide_header = self.column_widths(
            f'<table><header><tr><td colspan="4">Title</td></tr></header>{body}</table>')
        with_wide_footer = self.column_widths(
            f'<table><footer><tr><td colspan="4">Total</td></tr></footer>{body}</table>')

        self.assertEqual(on_its_own, with_wide_header,
                         msg='the header added columns the body does not have')
        self.assertEqual(on_its_own, with_wide_footer,
                         msg='the footer added columns the body does not have')

    def test_full_width_header_over_a_hidden_column(self):
        """A hidden column leaves the body narrower than the header that spans it."""
        body = '<tr><td>a</td><td hidden_column="1">b</td><td>c</td></tr>'

        with_header = self.column_widths(
            f'<table><header><tr><td colspan="3">Title</td></tr></header>{body}</table>')
        without_header = self.column_widths(f'<table>{body}</table>')

        self.assertEqual(2, len(with_header), msg='the hidden column should be gone')
        self.assertEqual(without_header, with_header,
                         msg='the header narrowed the body columns')

    def test_watermark_from_xml(self):
        xml = """
        <document title="Watermark Test" page_size="A4">
            <watermark rotation="45" font_size="80">DRAFT</watermark>
            <table>
                <tr>
                    <td>Hello world</td>
                </tr>
            </table>
        </document>
        """
        report_xml = ReportXML(test_mode=True)
        result = report_xml.load_xml_and_make_pdf(xml=xml)

        with fitz.open("pdf", result) as doc:
            self.assertIn("DRAFT", doc[0].get_text(), msg='Watermark text missing from generated PDF')

    @staticmethod
    def get_sample_objects():
        # Define the data for the table
        data = [['Name', 'Age'],
                ['John', 25],
                ['Mary', 30],
                ['Bob', 20],
                ]

        # Define the table style
        table_style = TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.gray),
            ('TEXTCOLOR', (0, 0), (-1, 0), colors.whitesmoke),
            ('ALIGN', (0, 0), (-1, 0), 'CENTER'),
            ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
            ('FONTSIZE', (0, 0), (-1, 0), 14),
            ('BOTTOMPADDING', (0, 0), (-1, 0), 12),
            ('BACKGROUND', (0, 1), (-1, -1), colors.beige),
            ('TEXTCOLOR', (0, 1), (-1, -1), colors.black),
            ('ALIGN', (0, 1), (-1, -1), 'CENTER'),
            ('FONTNAME', (0, 1), (-1, -1), 'Helvetica'),
            ('FONTSIZE', (0, 1), (-1, -1), 12),
            ('BOTTOMPADDING', (0, 1), (-1, -1), 6),
            ('TOPPADDING', (0, 1), (-1, -1), 6),
            ('GRID', (0, 0), (-1, -1), 1, colors.black),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.whitesmoke, colors.white])
        ])

        # Create the table object
        table = Table(data)

        # Apply the table style
        table.setStyle(table_style)

        path = os.path.join(Path(__file__).resolve().parent, 'test_data/images')

        sample_label = RLImage(os.path.join(path, 'sample_label.png'), width=50 * mm, height=200 * mm)
        small_image = RLImage(os.path.join(path, 'small_image.png'), width=20 * mm, height=20 * mm)

        return {'sample': table,
                'sample_label': sample_label,
                'small_image': small_image}


@contextlib.contextmanager
def no_runaway_build(seconds=5):
    """
    Fail with TimeoutError rather than hang if a build never finishes. SIGALRM only exists on
    some platforms and only works on the main thread; elsewhere this does nothing.
    """
    if not hasattr(signal, 'SIGALRM') or threading.current_thread() is not threading.main_thread():
        yield
        return

    def timed_out(*_):
        raise TimeoutError('the build did not finish: a table was probably split forever')

    previous = signal.signal(signal.SIGALRM, timed_out)
    signal.alarm(seconds)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous if previous is not None else signal.SIG_DFL)


class TableSplitTests(unittest.TestCase):
    """Where a table may break across pages. A4 portrait has a 277mm frame with 10mm borders."""

    KEPT_HEADER = '<tr row_height="20" keep_header_for_split="true"><td colspan="2">Kept</td></tr>'
    HEADER = '<header><tr row_height="10"><td>Head</td><td>h</td></tr></header>'
    FOOTER = '<footer><tr row_height="10"><td>Total</td><td>t</td></tr></footer>'

    @staticmethod
    def row(height, name):
        return f'<tr row_height="{height}"><td>{name}</td><td>x</td></tr>'

    @classmethod
    def rows(cls, *heights):
        """Rows named r1, r2, ... with the given heights in mm."""
        return ''.join(cls.row(height, f'r{number}') for number, height in enumerate(heights, 1))

    @staticmethod
    def words(table_xml, table_attributes='', before='', top_first=10, top_continuation=10, left_first=10,
              left_continuation=10):
        """Build a document holding one table, and return each page's words with their tops in mm."""
        xml = f"""
        <document title="Split Test" page_size="A4" page_orientation="portrait" page_style="blank"
                  border_top_first="{top_first}" border_bottom_first="10"
                  border_top_continuation="{top_continuation}" border_bottom_continuation="10"
                  border_left_first="{left_first}" border_left_continuation="{left_continuation}">
            {before}<table {table_attributes}>{table_xml}</table>
        </document>
        """
        with no_runaway_build():
            result = ReportXML(test_mode=True).load_xml_and_make_pdf(xml=xml)
        with fitz.open("pdf", result) as doc:
            return [[(word[4], word[1] / mm) for word in page.get_text('words')] for page in doc]

    @classmethod
    def pages(cls, table_xml, **kwargs):
        """Each page's words."""
        return [[word for word, _ in page] for page in cls.words(table_xml, **kwargs)]

    @staticmethod
    def row_names(words):
        """The row names (r0, r1, ...) among a page's words."""
        return [word for word in words if re.fullmatch(r'r\d+', word)]

    @classmethod
    def rows_by_page(cls, table_xml, **kwargs):
        """The row names on each page, so tests can compare whole layouts."""
        return [cls.row_names(page) for page in cls.pages(table_xml, **kwargs)]

    # The last resort: forcing a split where nothing else can place the table

    def test_a_row_too_tall_to_share_a_page_with_the_next_gets_a_page_of_its_own(self):
        """
        Every row fits a page, but no two fit together. The rest of the table may not split
        after its own first row, so even on a fresh page it could not be placed (LayoutError).
        """
        self.assertEqual([['r1'], ['r2'], ['r3'], ['r4']], self.rows_by_page(self.rows(180, 180, 180, 180)))

    def test_rows_that_fit_together_still_share_a_page(self):
        """A table that splits as it always did is laid out as before."""
        self.assertEqual([['r1', 'r2', 'r3'], ['r4', 'r5', 'r6']],
                         self.rows_by_page(self.rows(85, 85, 85, 85, 85, 85)))

    def test_under_a_footer_each_tall_row_still_gets_the_next_page(self):
        """
        With a footer the rest of the table follows a page break, at the top of a page as tall as
        any to come, so it is split there rather than moved on past an empty page.
        """
        self.assertEqual([['r1'], ['r2'], ['r3'], ['r4']],
                         self.rows_by_page(self.FOOTER + self.rows(170, 170, 170, 170)))

    def test_after_a_page_break_the_rest_may_still_move_on_to_a_taller_frame(self):
        """
        Each page has a 120mm frame then a 277mm one. A blank row puts a page break before the rest
        of the table, which lands in the short frame. ReportLab must still be free to move it on to
        the tall frame, where r2 fits, or a keep group fits whole, rather than force it.
        """
        cases = {
            'too tall for the short frame': ([100, 5, 130, 20], [KEEP_TYPE_NA] * 4),
            'keep group': ([100, 5, 100, 50], [KEEP_TYPE_NA, KEEP_TYPE_NA, KEEP_TYPE_START, KEEP_TYPE_END]),
        }
        for name, (heights, keep_with_next) in cases.items():
            with self.subTest(name):
                table = self.blank_table(['data', 'BLANK', 'data', 'data'], heights, keep_with_next=keep_with_next)
                buffer = io.BytesIO()
                doc = BaseDocTemplate(buffer)
                width, height = doc.pagesize
                doc.addPageTemplates([PageTemplate('page', [
                    Frame(10, height - 130 * mm, 280, 120 * mm, 0, 0, 0, 0, id='short'),
                    Frame(300, 10 * mm, 280, 277 * mm, 0, 0, 0, 0, id='tall')])])

                with no_runaway_build():
                    doc.build([table])

                with fitz.open('pdf', buffer.getvalue()) as pdf:
                    frames = [[(word[4], 'short' if word[0] < 290 else 'tall') for word in page.get_text('words')]
                              for page in pdf]
                self.assertEqual([[('r0', 'short')], [('r2', 'tall'), ('r3', 'tall')]], frames)

    def test_under_a_header_each_tall_row_still_gets_a_page_of_its_own(self):
        """
        The first table's no-progress guard counted the header the rest will repeat as rows carried
        over, and refused to split after one row: LayoutError. The first table never held that
        header, so placing a row of it is progress.
        """
        self.assertEqual([['r1'], ['r2'], ['r3'], ['r4']],
                         self.rows_by_page(self.HEADER + self.rows(170, 170, 170, 170)))

    def test_under_a_header_a_heading_kept_with_a_tall_first_row_still_builds(self):
        """
        A heading kept with the first row, and a header of two rows the rest repeats in its place: a
        table's own heading and Brought Forward line. Only the heading and the first row fit a page,
        which the guard took for no progress, as the rest is as long as the table.
        """
        header = self.HEADER.replace('</header>', '<tr row_height="10"><td>Brought</td><td>b</td></tr></header>')
        heading = '<tr row_height="10"><td>Heading</td><td>h</td></tr>'
        rows = '<keep>' + heading + self.row(200, 'r1') + '</keep>' + self.row(200, 'r2') + self.row(200, 'r3')

        pages = self.pages(header + rows)

        self.assertEqual([['r1'], ['r2'], ['r3']], [self.row_names(page) for page in pages])
        self.assertIn('Heading', pages[0])
        self.assertEqual([['Head', 'Brought']] * 2, [[word for word in page if word in ('Head', 'Brought')]
                                                      for page in pages[1:]])

    def test_under_a_header_a_table_part_way_down_a_page_still_moves_on_whole(self):
        """
        Only the first row fits the room left on the page. The table moves on whole, as it always did,
        rather than leaving that row at the foot of the page.
        """
        pages = self.rows_by_page(self.HEADER + self.rows(170, 170, 170),
                                  before=f'<table>{self.row(80, "r0")}</table>')

        self.assertEqual([['r0'], ['r1'], ['r2'], ['r3']], pages)

    def test_under_a_header_a_continuation_that_cannot_place_a_row_still_raises(self):
        """
        Only the first table may split off nothing but data under the header it repeats. The rest's
        second row is too tall to sit under that header on a fresh page, so the rest cannot be placed,
        and the build says so rather than splitting off the header alone, page after page.
        """
        with self.assertRaises(LayoutError):
            self.pages(self.HEADER + self.rows(170, 270, 170))

    def test_a_first_split_under_a_header_is_taken_once_the_table_has_moved_on(self):
        """
        Moving on again cannot help a table ReportLab has already moved on, even where a frame to come
        is taller: the first split is taken there. In a ReportXML document every page after the first
        is the continuation page, so a moved-on table is already at the top of a frame as tall as any
        to come; this arm decides only for a table without fixed column widths or a document that
        does not say which pages follow, so the condition is checked here directly.
        """
        table = EnhancedTable.__new__(EnhancedTable)
        table.initial, table._kept_header_inserted, table.repeatRows = True, False, 1
        with unittest.mock.patch.object(EnhancedTable, '_moving_on_cannot_help', return_value=False):
            table._postponed = True
            self.assertTrue(table._first_split_places_data(2, 500, 0))
            table._postponed = False
            self.assertFalse(table._first_split_places_data(2, 500, 0))

    def test_a_row_span_taller_than_a_page_is_split_across_pages(self):
        """
        Two 180mm rows sharing a spanned cell cannot fit one page. That raised LayoutError; now
        the span is cut, as the no-progress guard already does for spans taller than a page.
        """
        span = ('<tr row_height="180"><td rowspan="2">span</td><td>r1</td></tr>'
                '<tr row_height="180"><td>r2</td></tr>')

        self.assertEqual([['r1'], ['r2'], ['r3']], self.rows_by_page(span + self.row(180, 'r3')))

    # Moving on, or splitting where the table is

    def test_a_table_that_fits_a_roomier_later_page_still_moves_on_whole(self):
        """
        The first page has a deeper top border. Each table fits the next page whole but not the
        first, and cannot be split, so it moves on whole rather than being cut.
        """
        span = ('<tr row_height="120"><td rowspan="2">span</td><td>r1</td></tr>'
                '<tr row_height="120"><td>r2</td></tr>')
        keep = '<keep>' + self.rows(130, 130) + '</keep>'
        cases = {
            'span': (span, ''),
            # a footer is reserved below every row, even though a table that fits whole needs none
            'footer and span': (self.FOOTER + span, ''),
            'footer and keep group': (self.FOOTER + keep, ''),
            # min_rows_bottom ties the last rows together, so there is no split position at all
            'min_rows_bottom': (self.rows(130, 130), 'min_rows_bottom="2"'),
        }
        for name, (table_xml, table_attributes) in cases.items():
            with self.subTest(name):
                self.assertEqual([[], ['r1', 'r2']],
                                 self.rows_by_page(table_xml, table_attributes=table_attributes, top_first=60))

    def test_a_keep_group_that_a_roomier_later_page_can_split_at_still_moves_on(self):
        """
        The keep group (240mm) does not fit the first page, but on the taller pages to come it fits
        and the table can split after it, so the table moves on rather than cutting the group.
        """
        rows = '<keep>' + self.rows(120, 120) + '</keep>' + self.row(120, 'r3')

        self.assertEqual([[], ['r1', 'r2'], ['r3']], self.rows_by_page(rows, top_first=60))

    def test_a_keep_group_too_tall_for_any_page_starts_on_the_first(self):
        """
        The continuation pages are taller, but the group fits none of them, so moving the table
        on would only have left the first page empty before cutting the group anyway.
        """
        rows = '<keep>' + self.rows(130, 130) + '</keep>' + self.row(130, 'r3')

        self.assertEqual([['r1'], ['r2'], ['r3']], self.rows_by_page(rows, top_first=60, top_continuation=40))

    def test_after_a_page_break_a_taller_first_page_does_not_leave_a_page_empty(self):
        """
        The span (280mm) would fit the first page, which has the shallower top border, but not a
        continuation page. The first page never recurs, so moving on cannot help.
        """
        span = ('<tr row_height="140"><td rowspan="2">span</td><td>r1</td></tr>'
                '<tr row_height="140"><td>r2</td></tr>')

        pages = self.rows_by_page(span, before=f'<table>{self.row(30, "r0")}</table><page_break/>', top_first=5)

        self.assertEqual([['r0'], ['r1'], ['r2']], pages)

    def test_a_wider_page_to_come_does_not_leave_a_page_empty(self):
        """
        Columns from XML have fixed widths, so a wider continuation page wraps no row shorter and
        cannot help the keep group fit.
        """
        rows = '<keep>' + self.rows(180, 180) + '</keep>' + self.row(180, 'r3')

        self.assertEqual([['r1'], ['r2'], ['r3']],
                         self.rows_by_page(rows, left_first=20, left_continuation=0))

    # Kept headers (keep_header_for_split)

    def test_a_kept_header_is_repeated_on_each_page(self):
        pages = self.pages(self.KEPT_HEADER + self.rows(100, 100, 100, 100))

        self.assertEqual(2, len(pages))
        for words in pages:
            self.assertIn('Kept', words)

    def test_a_kept_header_without_any_spans_is_repeated_on_each_page(self):
        """ReportLab only sets _colSpanCells on a table with spans, so splitting one without crashed."""
        header = '<tr row_height="20" keep_header_for_split="true"><td>Kept</td><td>k</td></tr>'

        pages = self.pages(header + self.rows(100, 100, 100, 100))

        self.assertEqual(2, len(pages))
        for words in pages:
            self.assertIn('Kept', words)

    def test_a_row_too_tall_to_sit_under_a_kept_header_raises_rather_than_looping(self):
        """
        A row cannot share a page with the kept header. These raise LayoutError on 0.2.25 too, but
        with the last resort, splitting after the kept header alone gives a rest that is the same
        table again; unguarded, that made pages holding only the header until memory ran out.
        """
        cases = [
            self.rows(100, 100, 270, 100),
            self.rows(270, 270, 270),
            # 255mm fits under the kept header alone, but not with the footer as well
            self.FOOTER + self.rows(100, 100, 255, 100),
        ]
        for rows in cases:
            with self.subTest(rows=rows):
                with self.assertRaises(LayoutError):
                    self.pages(self.KEPT_HEADER + rows)

    def test_a_kept_header_that_breaks_to_a_new_page_still_builds(self):
        """
        The kept header row itself has break="true", so it starts the rest of the table. That rest
        is as long as the table it came from, but its first row is a plain copy of the kept header,
        so it is not the same table again, and the progress guard must not refuse it.
        """
        kept = '<tr row_height="20" keep_header_for_split="true" break="true"><td colspan="2">Kept</td></tr>'

        pages = self.rows_by_page(self.row(265, 'r1') + kept + self.row(100, 'r2') + self.row(100, 'r3') +
                                  self.row(100, 'r4') + self.row(100, 'r5'))

        self.assertEqual([['r1'], ['r2', 'r3'], ['r4', 'r5']], pages)

    def test_a_kept_header_above_a_keep_group_taller_than_a_page_is_left_alone(self):
        """
        Only the kept header fits the first page, and the group then splits as it did on 0.2.25.
        The rest has as many rows as the table but is not the same table, so it is not refused.
        """
        rows = '<keep>' + self.rows(60, 180, 60) + '</keep>'

        pages = self.pages(self.KEPT_HEADER + rows)

        self.assertEqual([[], ['r1', 'r2'], ['r3']], [self.row_names(page) for page in pages])
        for words in pages:
            self.assertIn('Kept', words)

    def test_a_kept_header_under_a_header_keeps_its_own_height_and_style(self):
        """
        A table's rest gains the header rows and the kept header, and puts the header first. Its
        style commands always did, but its rows, heights and cell styles put the kept header first,
        so on continuation pages each took the other's height, background and lines. Its kept header
        markers also skipped the header rows, so splitting it again ran off the end (IndexError).
        """
        header = '<header><tr row_height="10" style="background:#ff0000"><td>Head</td><td>h</td></tr></header>'
        kept = ('<tr row_height="20" style="background:#0000ff" keep_header_for_split="true">'
                '<td colspan="2">Kept</td></tr>')
        xml = f"""
        <document title="Split Test" page_size="A4" page_orientation="portrait" page_style="blank"
                  border_top_first="10" border_bottom_first="10"
                  border_top_continuation="10" border_bottom_continuation="10">
            <table>{header}{kept}{self.rows(60, 60, 180, 240, 180)}</table>
        </document>
        """
        with no_runaway_build():
            result = ReportXML(test_mode=True).load_xml_and_make_pdf(xml=xml)

        with fitz.open("pdf", result) as doc:
            pages = [([(word[4], word[1] / mm) for word in page.get_text('words')],
                      {self.colour(drawing['fill']): (drawing['rect'].y0 / mm, drawing['rect'].y1 / mm)
                       for drawing in page.get_drawings() if drawing.get('fill')})
                     for page in doc]
        self.assertEqual([['r1', 'r2'], ['r3'], ['r4'], ['r5']],
                         [self.row_names(word for word, _ in words) for words, _ in pages])
        for number, (words, bands) in enumerate(pages[1:], 2):
            with self.subTest(page=number):
                tops = dict(words)
                self.assertEqual(['Head', 'h', 'Kept'], [word for word, _ in words][:3])
                self.assertEqual((10, 20), tuple(round(y) for y in bands['ff0000']))
                self.assertEqual((20, 40), tuple(round(y) for y in bands['0000ff']))
                self.assertTrue(20 < tops['Kept'] < 40)

    @staticmethod
    def colour(rgb):
        return ''.join(f'{round(channel * 255):02x}' for channel in rgb)

    def test_a_kept_header_after_a_header_is_repeated_in_place_of_the_row_before(self):
        """
        On 0.2.25 the third page repeated row r6 where the kept header belongs, as the rest's
        kept header markers did not line up with its rows.
        """
        rows = self.rows(60, 60, 60, 60, 60, 60) + self.KEPT_HEADER + ''.join(
            self.row(60, f'r{number}') for number in range(7, 11))

        pages = self.pages(self.HEADER + rows)

        self.assertEqual(3, len(pages))
        self.assertEqual(['Head', 'Kept', 'r9', 'r10'],
                         [word for word in pages[2] if word in ('Kept', 'Head') or re.fullmatch(r'r\d+', word)])

    def test_under_a_header_a_keep_group_still_moves_on_whole(self):
        """
        The first table's rest gains the header rows, so it has as many rows as the table though
        it is not the same table. The progress guard took that for no progress and raised.
        """
        header = self.HEADER.replace('</header>', '<tr row_height="10"><td>Head2</td><td>h</td></tr></header>')
        rows = self.row(100, 'r1') + '<keep>' + self.row(150, 'r2') + self.row(100, 'r3') + '</keep>' + self.row(100, 'r4')

        pages = self.pages(header + rows)

        self.assertEqual([['r1', 'r2'], ['r3', 'r4']], [self.row_names(page) for page in pages])
        self.assertIn('Head2', pages[1])

    def test_a_header_that_grows_part_way_through_still_splits(self):
        """
        The header changes to a two row one for r4. The rest after r3 is then as long as the table
        it came from, though r3 was placed, so the progress guards took it for no progress.
        """
        header = self.HEADER.replace('<header>', '<header output="0">')
        longer = ('<header output="0"><tr row_height="10"><td>HeadA</td><td>h</td></tr>'
                  '<tr row_height="10"><td>HeadB</td><td>h</td></tr></header>')

        pages = self.pages(header + self.KEPT_HEADER + self.rows(100, 100, 100) + longer +
                           self.row(150, 'r4') + self.row(60, 'r5'))

        self.assertEqual([['r1', 'r2'], ['r3'], ['r4', 'r5']], [self.row_names(page) for page in pages])
        self.assertEqual(['HeadA', 'HeadB', 'Kept'], [word for word in pages[2] if word in ('HeadA', 'HeadB', 'Kept')])

    def test_a_keep_group_under_a_header_and_a_taller_kept_header_is_cut_rather_than_raise(self):
        """
        The keep group (260mm) cannot sit under the 6mm header and 30mm kept header on any page.
        0.2.25 only fitted it by drawing that header band 12mm tall; at the right height the split
        falls back to the largest position that fits, as it does for any group too tall for a page.
        """
        header = '<header><tr row_height="6"><td>Head</td><td>h</td></tr></header>'
        kept = '<tr row_height="30" keep_header_for_split="true"><td colspan="2">Kept</td></tr>'
        rows = self.rows(200, 200) + '<keep>' + self.row(130, 'r3') + self.row(130, 'r4') + '</keep>'

        self.assertEqual([['r1'], ['r2'], ['r3'], ['r4']], self.rows_by_page(header + kept + rows))

    def test_a_row_span_cut_under_a_kept_header_starts_below_it(self):
        """
        The rest of a cut row span was not moved down for the kept header put back above it, so the
        span took in the kept header's row and drew "Kept" inside it.
        """
        span = ('<tr row_height="200"><td rowspan="3">span</td><td>r1</td></tr>'
                '<tr row_height="60"><td>r2</td></tr><tr row_height="60"><td>r3</td></tr>')

        words = self.words(self.KEPT_HEADER + span + self.row(60, 'r4'))

        last = dict(words[-1])
        self.assertEqual(['r2', 'r3', 'r4'], self.row_names(word for word, _ in words[-1]))
        self.assertLess(last['Kept'], 30)  # the kept header's own 20mm row at the top of the page

    def test_a_kept_header_is_not_repeated_straight_under_itself(self):
        """
        Only the kept header fits under itself before a row span taller than the rest of the page.
        The rest of the table is not forced part way down the first page, which would print the
        kept header twice in a row; it moves on.
        """
        span = ('<tr row_height="200"><td rowspan="3">span</td><td>r1</td></tr>'
                '<tr row_height="60"><td>r2</td></tr><tr row_height="60"><td>r3</td></tr>')

        pages = self.pages(self.KEPT_HEADER + span)

        self.assertEqual([1, 1, 1], [page.count('Kept') for page in pages])

    def test_auto_height_rows_do_not_count_as_fitting_a_later_page(self):
        """
        With auto row heights and a row span, ReportLab marks rows past the frame with negative
        placeholder heights. Summed, they read as fitting a taller page to come, so the table was
        moved on past an empty first page before being split all the same.
        """
        rows = ('<tr><td rowspan="2">sp</td><td>r1</td></tr><tr><td>r2</td></tr>' + self.row(140, 'r3') +
                self.row(140, 'r4') + ''.join(f'<tr><td>r{number}</td><td>x</td></tr>' for number in range(5, 8)))

        pages = self.rows_by_page(rows, table_attributes='min_rows_top="4"', top_first=60)

        self.assertEqual([['r1', 'r2', 'r3'], ['r4', 'r5', 'r6', 'r7']], pages)

    # BLANK rows (row types cannot be set from XML, so these build tables directly)

    @staticmethod
    def blank_table(row_types, heights, repeat_rows=0, keep_with_next=None, keep_header_rows=()):
        count = len(row_types)
        return EnhancedTable({'row_data': [[f'r{number}' if row_type != 'BLANK' else '']
                                           for number, row_type in enumerate(row_types)],
                              'row_properties': [{'row_type': row_type} for row_type in row_types],
                              'keep_with_next': keep_with_next or [KEEP_TYPE_NA] * count,
                              'headers_index': [None] * count,
                              'footers_index': [None] * count},
                             headers=[], footers=[],
                             keep_header_rows=[None] * count if keep_header_rows == () else keep_header_rows,
                             row_heights=[height * mm for height in heights], repeat_rows=repeat_rows,
                             initial=True)

    def test_a_forced_split_after_a_blank_first_row_keeps_the_row(self):
        """
        No two rows fit a page, so the split goes after the first row. That row is blank, and
        dropping blank rows at a split left the first part with no rows, which ReportLab refused.
        """
        table = self.blank_table(['BLANK', 'data', 'data', 'data'], [180, 180, 180, 180])
        buffer = io.BytesIO()

        with no_runaway_build():
            SimpleDocTemplate(buffer, topMargin=10 * mm, bottomMargin=10 * mm).build([table])

        with fitz.open('pdf', buffer.getvalue()) as doc:
            pages = [page.get_text().split() for page in doc]
        self.assertEqual([[], ['r1'], ['r2'], ['r3']], pages)

    @staticmethod
    def build_pages(table):
        """Build a table on A4 with 10mm top and bottom margins, and return each page's words."""
        buffer = io.BytesIO()
        with no_runaway_build():
            SimpleDocTemplate(buffer, topMargin=10 * mm, bottomMargin=10 * mm).build([table])
        with fitz.open('pdf', buffer.getvalue()) as doc:
            return [page.get_text().split() for page in doc]

    def test_a_kept_header_before_a_blank_row_split_is_the_kept_header(self):
        """
        The split falls after a blank row, which the first part drops. The kept header was then
        looked up one row too far down, so the data row r1 was repeated in its place.
        """
        table = self.blank_table(['data', 'data', 'data', 'BLANK', 'data', 'data'], [20, 100, 100, 5, 100, 100],
                                 keep_header_rows=['true', None, None, None, None, None])

        self.assertEqual([['r0', 'r1', 'r2'], ['r0', 'r4', 'r5']], self.build_pages(table))

    def test_a_table_without_kept_header_markers_still_splits(self):
        """keep_header_rows=None, as a table built directly may have, raised TypeError at any split."""
        table = self.blank_table(['data'] * 4, [100] * 4, keep_header_rows=None)

        self.assertEqual([['r0', 'r1'], ['r2', 'r3']], self.build_pages(table))

    def test_a_blank_row_after_repeated_rows_still_becomes_a_page_break(self):
        """Only a blank first row is kept at a split; after repeated rows it is dropped as before."""
        table = self.blank_table(['data', 'BLANK', 'data', 'data'], [20, 10, 100, 100], repeat_rows=1)
        table.wrap(500, 77 * mm)

        parts = table.split(500, 77 * mm)

        self.assertEqual([EnhancedTable, PageBreak, EnhancedTable], [type(part) for part in parts])
        self.assertEqual(1, len(parts[0]._rowHeights))


class ColumnWidthTests(unittest.TestCase):
    """
    Unit tests for process_column_widths, which the golden image reports barely cover -
    keep_with_next.xml is the only one using a percentage, and it is a plain 70%.
    """

    table_width = 200.0  # millimetres, the units process_column_widths expects

    def assert_widths(self, col_widths, expected_mm):
        """
        Widths come back in points, so divide by mm to compare them in millimetres.
        """
        actual = ReportXML.process_column_widths(col_widths, self.table_width)
        self.assertEqual(len(actual), len(expected_mm), msg='wrong number of columns')
        for index, (got, expected) in enumerate(zip(actual, expected_mm)):
            self.assertAlmostEqual(got / mm, expected, places=6,
                                   msg=f'column {index} is {got / mm}mm, expected {expected}mm')

    # the units contract, so that "fixing" the mm/points split fails loudly here

    def test_widths_are_returned_in_points(self):
        widths = ReportXML.process_column_widths([None, None], self.table_width)
        self.assertAlmostEqual(sum(widths), self.table_width * mm, places=6)

    # percentages over 100 used to push undefined columns negative

    def test_percentage_over_100_does_not_go_negative(self):
        self.assert_widths([ColumnWidthPercentage(120), None], [240.0, 0.0])

    def test_percentage_over_100_clamps_every_undefined_column(self):
        self.assert_widths([ColumnWidthPercentage(60), ColumnWidthPercentage(70), None, None],
                           [120.0, 140.0, 0.0, 0.0])

    def test_percentages_at_100_leave_undefined_column_empty(self):
        self.assert_widths([ColumnWidthPercentage(100), None], [200.0, 0.0])

    def test_percentages_just_under_100_are_not_clamped(self):
        self.assert_widths([ColumnWidthPercentage(99.9), None], [199.8, 0.2])

    # behaviour the clamp must leave alone

    def test_undefined_column_takes_the_remaining_percentage(self):
        self.assert_widths([ColumnWidthPercentage(70), None], [140.0, 60.0])

    def test_undefined_columns_share_the_table_equally(self):
        third = self.table_width / 3
        self.assert_widths([None, None, None], [third, third, third])

    def test_percentages_are_shares_of_what_the_fixed_columns_leave(self):
        # 70% of the remaining 150mm, not 70% of the whole 200mm table
        self.assert_widths([50.0, ColumnWidthPercentage(70), None], [50.0, 105.0, 45.0])

    def test_percentages_under_100_leave_the_table_short(self):
        self.assert_widths([ColumnWidthPercentage(70)], [140.0])

    def test_fixed_columns_wider_than_the_table_clamp_the_remainder(self):
        self.assert_widths([150.0, 100.0, None], [150.0, 100.0, 0.0])

    def test_all_fixed_columns_are_used_as_is(self):
        self.assert_widths([50.0, 50.0], [50.0, 50.0])


class ScaledSvgSizeTests(unittest.TestCase):
    """
    A ratio scaled svg and a ruler are drawn at true size: measured in the finished pdf, a line
    n units long at 1:r is n / r millimetres, whichever svglib version draws it.
    """

    @staticmethod
    def pdf_from_xml(body):
        report_xml = ReportXML(test_mode=True)
        result = report_xml.load_xml_and_make_pdf(
            f'<document page_size="A4" page_orientation="portrait">{body}</document>')
        return fitz.open('pdf', result.getvalue())

    @staticmethod
    def longest_lines_mm(document):
        """The longest horizontal and the longest vertical line on the first page, in millimetres."""
        across, down = [0.0], [0.0]
        for drawing in document[0].get_drawings():
            for item in drawing['items']:
                if item[0] != 'l':
                    continue
                start, end = item[1], item[2]
                if abs(start.y - end.y) < 0.01:
                    across.append(abs(start.x - end.x))
                if abs(start.x - end.x) < 0.01:
                    down.append(abs(start.y - end.y))
        return max(across) / mm, max(down) / mm

    @staticmethod
    def font_sizes(document):
        return [span['size'] for block in document[0].get_text('dict')['blocks']
                for line in block.get('lines', []) for span in line['spans']]

    def test_ratio_svg_is_true_size(self):
        svg = ('<svg data-ratio="1:10" data-units="mm" width="800" height="2000">'
               '<line x1="0" y1="0" x2="762" y2="0" stroke="black"/>'
               '<line x1="0" y1="0" x2="0" y2="1981" stroke="black"/></svg>')
        across, down = self.longest_lines_mm(self.pdf_from_xml(f'<table><tr><td>{svg}</td></tr></table>'))
        self.assertAlmostEqual(76.2, across, delta=0.05)
        self.assertAlmostEqual(198.1, down, delta=0.05)

    def test_ratio_svg_text_keeps_its_size(self):
        svg = ('<svg data-ratio="1:1" data-units="mm" width="100" height="50">'
               '<text x="10" y="20">no size</text>'
               '<text x="10" y="40" font-size="12">twelve</text></svg>')
        sizes = self.font_sizes(self.pdf_from_xml(f'<table><tr><td>{svg}</td></tr></table>'))
        self.assertEqual(2, len(sizes))
        for size in sizes:
            self.assertAlmostEqual(12, size, delta=0.01)

    def test_ratio_svg_keeps_explicit_units(self):
        from django_advanced_pdf.engine.svg_tools.svg_scaled_renderer import PX_TO_PT

        texts = []
        if PX_TO_PT != 1:
            # svglib 1.5.1 reads pt as 1.25pt, and svglib 1 has no rem
            texts = ['<text x="10" y="20" font-size="12pt">points</text>',
                     '<text x="10" y="40" font-size="1rem">root</text>']
        svg = ('<svg data-ratio="1:1" data-units="mm" width="100" height="50">'
               '<line x1="0" y1="0" x2="30mm" y2="0" stroke="black"/>'
               '<line x1="0" y1="0" x2="0" y2="0.5in" stroke="black"/>'
               f'{"".join(texts)}</svg>')
        document = self.pdf_from_xml(f'<table><tr><td>{svg}</td></tr></table>')
        across, down = self.longest_lines_mm(document)
        self.assertAlmostEqual(30, across, delta=0.05)
        self.assertAlmostEqual(12.7, down, delta=0.05)
        sizes = self.font_sizes(document)
        self.assertEqual(len(texts), len(sizes))
        for size in sizes:
            self.assertAlmostEqual(12, size, delta=0.01)

    def test_ratio_svg_applies_its_stylesheet(self):
        svg = ('<svg data-ratio="1:1" data-units="mm" width="100" height="50">'
               '<style>.label {font-size:24}</style>'
               '<text class="label" x="10" y="20">styled</text></svg>')
        sizes = self.font_sizes(self.pdf_from_xml(f'<table><tr><td>{svg}</td></tr></table>'))
        self.assertEqual(1, len(sizes))
        self.assertAlmostEqual(24, sizes[0], delta=0.01)

    def test_ruler_in_a_table_is_true_size(self):
        across, _ = self.longest_lines_mm(self.pdf_from_xml('<table><tr><td><ruler data-ratio="1:10"/></td></tr></table>'))
        self.assertAlmostEqual(50, across, delta=0.05)

    def test_ruler_drawn_to_a_canvas_is_true_size(self):
        from io import BytesIO
        from reportlab.pdfgen.canvas import Canvas
        from django_advanced_pdf.engine.svg_tools.svg_ruler import SVGScaledRuler

        buffer = BytesIO()
        canvas = Canvas(buffer)
        SVGScaledRuler().draw_to_canvas(canvas=canvas, x=20, y=20, ratio='1:20')
        canvas.save()
        document = fitz.open('pdf', buffer.getvalue())
        across, _ = self.longest_lines_mm(document)
        self.assertAlmostEqual(50, across, delta=0.05)
        for size in self.font_sizes(document):
            self.assertAlmostEqual(12, size, delta=0.01)


class ContinuationPageUsedTests(unittest.TestCase):

    @staticmethod
    def pager():
        from io import BytesIO
        from reportlab.lib.pagesizes import A4
        return BasePager(heading='', filename=BytesIO(), pagesize=A4,
                         border_top_continuation=5 * mm)

    def test_first_page_values_are_copied_to_continuation_pages(self):
        pager = self.pager()
        pager.set_page_used(left=10 * mm, top=20 * mm)
        self.assertEqual(10 * mm, pager.page_used_left(first_page=False))
        self.assertEqual(20 * mm, pager.page_used_top(first_page=False))

    def test_continuation_values_are_set_separately(self):
        pager = self.pager()
        pager.set_page_used(top=20 * mm, bottom=15 * mm, top_continuation=40 * mm)
        self.assertEqual(20 * mm, pager.page_used_top())
        self.assertEqual(40 * mm, pager.page_used_top(first_page=False))
        # bottom has no continuation value, so it is copied as before
        self.assertEqual(15 * mm, pager.page_used_bottom(first_page=False))

    def test_continuation_value_can_be_smaller_than_the_first_page(self):
        pager = self.pager()
        pager.set_page_used(top=40 * mm, top_continuation=10 * mm)
        self.assertEqual(40 * mm, pager.page_used_top())
        self.assertEqual(10 * mm, pager.page_used_top(first_page=False))

    def test_continuation_value_never_shrinks_the_space_already_reserved(self):
        pager = self.pager()
        pager.set_page_used(top_continuation=2 * mm)
        self.assertEqual(5 * mm, pager.page_used_top(first_page=False))

    def test_later_first_page_value_does_not_overwrite_a_continuation_value(self):
        pager = self.pager()
        pager.set_page_used(top=20 * mm, top_continuation=60 * mm)
        pager.set_page_used(top=30 * mm)
        self.assertEqual(30 * mm, pager.page_used_top())
        self.assertEqual(60 * mm, pager.page_used_top(first_page=False))

    def test_later_continuation_value_only_grows(self):
        pager = self.pager()
        pager.set_page_used(top_continuation=40 * mm)
        pager.set_page_used(top_continuation=30 * mm)
        self.assertEqual(40 * mm, pager.page_used_top(first_page=False))
        pager.set_page_used(top_continuation=50 * mm)
        self.assertEqual(50 * mm, pager.page_used_top(first_page=False))

    def test_smaller_continuation_value_replaces_a_copied_value(self):
        pager = self.pager()
        pager.set_page_used(top=40 * mm)
        pager.set_page_used(top=40 * mm, top_continuation=10 * mm)
        self.assertEqual(40 * mm, pager.page_used_top())
        self.assertEqual(10 * mm, pager.page_used_top(first_page=False))

    def test_smaller_continuation_value_works_on_a_border_pager(self):
        from io import BytesIO
        from reportlab.lib.pagesizes import A4
        from django_advanced_pdf.pagers.border import BorderPager

        class ShortContinuationPager(BorderPager):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                # BorderPager.__init__ has already reserved 5 mm at the top of both pages
                self.set_page_used(top_continuation=2 * mm)

        pager = ShortContinuationPager(heading='', filename=BytesIO(), pagesize=A4)
        self.assertAlmostEqual(5 * mm, pager.page_used_top())
        self.assertEqual(2 * mm, pager.page_used_top(first_page=False))

    def test_continuation_pages_start_lower_in_the_pdf(self):
        class TallContinuationPager(BasePager):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.set_page_used(top=20 * mm, top_continuation=60 * mm)

        class TallContinuationReport(ReportXML):
            default_pager = TallContinuationPager

        paragraphs = ''.join(f'<p>line {n}</p>' for n in range(120))
        result = TallContinuationReport(test_mode=True).load_xml_and_make_pdf(
            f'<document page_size="A4" page_orientation="portrait">{paragraphs}</document>')
        with fitz.open('pdf', result.getvalue()) as document:
            self.assertGreater(len(document), 1)
            first_line_top = [min(block[1] for block in page.get_text('blocks')) / mm for page in document]
        self.assertAlmostEqual(40, first_line_top[1] - first_line_top[0], delta=0.5)


class SectionTests(unittest.TestCase):
    """<section>: named runs of elements a layout can break and space, with a report of where each landed."""

    @staticmethod
    def lines(count, prefix='line'):
        return ''.join(f'<p>{prefix} {n}</p>' for n in range(count))

    def build(self, body, layout=None):
        report = ReportXML(test_mode=True, layout=layout)
        result = report.load_xml_and_make_pdf(f'<document page_size="A4" page_orientation="portrait">{body}</document>')
        with fitz.open('pdf', result.getvalue()) as document:
            pages = [page.get_text() for page in document]
        return report, pages

    @staticmethod
    def section(report, key):
        return next(section for section in report.layout_report['sections'] if section['key'] == key)

    def test_a_section_with_no_layout_prints_as_its_children(self):
        body = self.lines(5) + '<page_break/>' + self.lines(5, 'terms')
        sectioned = (f'<section key="intro">{self.lines(5)}</section>'
                     f'<section key="terms" break="true">{self.lines(5, "terms")}</section>')
        _, plain = self.build(body)
        report, pages = self.build(sectioned)
        self.assertEqual(plain, pages)
        self.assertEqual(2, report.layout_report['pages'])
        self.assertEqual([1, 2], [s['page'] for s in report.layout_report['sections']])

    def test_a_section_inside_another_prints_as_part_of_it(self):
        body = (f'<section key="outer">{self.lines(3)}'
                f'<section key="inner" break="true">{self.lines(3, "inner")}</section>{self.lines(2, "after")}'
                '</section>')
        report, pages = self.build(body, layout={'inner': {'page_break': True}})
        self.assertEqual(1, len(pages))
        self.assertIn('inner 2', pages[0])
        self.assertEqual(['outer'], [s['key'] for s in report.layout_report['sections']])
        self.assertEqual(1, self.section(report, 'outer')['page'])

    def test_no_sections_no_report(self):
        report, _ = self.build(self.lines(3))
        self.assertIsNone(report.layout_report)

    def test_page_break_starts_the_section_on_a_new_page(self):
        body = f'<section key="a">{self.lines(3)}</section><section key="b">{self.lines(3, "b")}</section>'
        report, pages = self.build(body, layout={'b': {'page_break': True}})
        self.assertEqual(2, len(pages))
        self.assertNotIn('b 0', pages[0])
        self.assertEqual(2, self.section(report, 'b')['page'])

    def test_page_break_on_a_section_already_at_the_top_adds_no_blank_page(self):
        body = f'<section key="a">{self.lines(3)}</section><section key="b">{self.lines(3, "b")}</section>'
        report, pages = self.build(body, layout={'a': {'page_break': True}})
        self.assertEqual(1, len(pages))

    def test_page_break_false_takes_away_the_templates_break(self):
        body = (f'<section key="a">{self.lines(3)}</section>'
                f'<section key="terms" break="true">{self.lines(3, "terms")}</section>')
        report, pages = self.build(body, layout={'terms': {'page_break': False}})
        self.assertEqual(1, len(pages))
        self.assertEqual(1, self.section(report, 'terms')['page'])

    def test_space_above_moves_the_section_down(self):
        body = f'<section key="a">{self.lines(3)}</section><section key="b">{self.lines(3, "b")}</section>'
        before, _ = self.build(body)
        after, _ = self.build(body, layout={'b': {'space_above': 12}})
        self.assertAlmostEqual(12, self.section(after, 'b')['top_mm'] - self.section(before, 'b')['top_mm'], delta=0.2)

    def test_a_section_that_moves_on_reports_the_page_it_landed_on(self):
        # Something that can't split, too tall for what is left of page 1, moves whole to page 2: the section
        # must report page 2, not the page it would have started on.
        body = f'{self.lines(62)}<section key="block"><spacer style="height:50"/><p>after the block</p></section>'
        report, pages = self.build(body)
        self.assertEqual(2, self.section(report, 'block')['page'])
        self.assertIn('after the block', pages[1])

    def test_a_split_section_reports_its_last_page(self):
        body = f'<section key="long">{self.lines(150)}</section><section key="after">{self.lines(1, "end")}</section>'
        report, pages = self.build(body)
        long = self.section(report, 'long')
        self.assertEqual(1, long['page'])
        self.assertEqual(len(pages), long['end_page'])
        self.assertEqual(len(pages), self.section(report, 'after')['page'])

    def test_space_at_the_foot_of_a_page_is_not_carried_over(self):
        # 62 lines leave about 34 mm; a 50 mm spacer can't split, so b moves on whatever the space above it.
        body = (f'<section key="a">{self.lines(62)}</section>'
                f'<section key="b"><spacer style="height:50"/><p>b</p></section>')
        plain, _ = self.build(body)
        for space in (20, 80):
            spaced, _ = self.build(body, layout={'b': {'space_above': space}})
            self.assertEqual(2, self.section(spaced, 'b')['page'])
            self.assertEqual(self.section(plain, 'b')['top_mm'], self.section(spaced, 'b')['top_mm'])

    @staticmethod
    def first_size(document_bytes, text):
        """The font size ``text`` is printed at."""
        with fitz.open('pdf', document_bytes) as document:
            for page in document:
                for block in page.get_text('dict')['blocks']:
                    for line in block.get('lines', []):
                        for span in line['spans']:
                            if text in span['text']:
                                return span['size']
        return None

    def build_bytes(self, body, layout=None):
        report = ReportXML(test_mode=True, layout=layout)
        return report, report.load_xml_and_make_pdf(
            f'<document page_size="A4" page_orientation="portrait">{body}</document>').getvalue()

    def test_font_scale_prints_the_sections_text_larger_or_smaller(self):
        body = f'<section key="a">{self.lines(3)}</section><section key="b">{self.lines(3, "b")}</section>'
        _, plain = self.build_bytes(body)
        for scale in (0.8, 1.2):
            _, scaled = self.build_bytes(body, layout={'b': {'font_scale': scale}})
            self.assertAlmostEqual(self.first_size(plain, 'b 0') * scale, self.first_size(scaled, 'b 0'), delta=0.05)
            self.assertAlmostEqual(self.first_size(plain, 'line 0'), self.first_size(scaled, 'line 0'), delta=0.05)

    @staticmethod
    def words(document_bytes, text):
        """Each line ``text`` is on, as ``(x0, x1, y)``, from the first page."""
        with fitz.open('pdf', document_bytes) as document:
            return [(w[0], w[2], round(w[3])) for w in document[0].get_text('words') if w[4] == text]

    def test_larger_text_wraps_afresh_in_the_same_width(self):
        text = ' '.join(f'word{n}' for n in range(120))
        body = (f'<section key="p"><p>{text}</p></section>'
                f'<section key="t"><table><tr><td width="40%"><![CDATA[{text}]]></td><td>right</td></tr></table>'
                '</section>')

        def lines(document_bytes):
            with fitz.open('pdf', document_bytes) as document:
                spans = [line for block in document[0].get_text('dict')['blocks'] for line in block.get('lines', [])]
                return [line['bbox'] for line in spans if 'word' in ''.join(s['text'] for s in line['spans'])]
        _, plain = self.build_bytes(body)
        _, larger = self.build_bytes(body, layout={'p': {'font_scale': 1.4}, 't': {'font_scale': 1.4}})
        plain_lines, larger_lines = lines(plain), lines(larger)
        # More lines, none of them reaching further right than the widest line printed at the template's size.
        self.assertGreater(len(larger_lines), len(plain_lines))
        self.assertLessEqual(max(box[2] for box in larger_lines), max(box[2] for box in plain_lines) + 1)
        # The table's second column has not moved.
        self.assertAlmostEqual(self.words(plain, 'right')[0][0], self.words(larger, 'right')[0][0], delta=0.5)

    def test_pictures_and_space_are_not_scaled(self):
        body = (f'<section key="a">{self.lines(1)}</section>'
                f'<section key="b"><spacer style="height:30"/><p>after</p></section>')
        before, _ = self.build(body)
        after, _ = self.build(body, layout={'b': {'font_scale': 2}})
        self.assertEqual(self.section(before, 'b')['top_mm'], self.section(after, 'b')['top_mm'])
        _, plain = self.build_bytes(body)
        _, larger = self.build_bytes(body, layout={'b': {'font_scale': 2}})
        # The 30 mm (85 pt) spacer is still 30 mm: "after" ends where it did, but for its line being twice as tall.
        self.assertAlmostEqual(self.words(plain, 'after')[0][2], self.words(larger, 'after')[0][2], delta=20)

    def test_a_style_shared_with_another_section_is_left_alone(self):
        body = (f'<section key="a"><p class="x">one</p></section><section key="b"><p class="x">two</p></section>')
        body = '<style>x { font_size:9; }</style>' + body
        _, plain = self.build_bytes(body)
        _, scaled = self.build_bytes(body, layout={'b': {'font_scale': 1.5}})
        self.assertAlmostEqual(self.first_size(plain, 'one'), self.first_size(scaled, 'one'), delta=0.05)
        self.assertAlmostEqual(self.first_size(plain, 'two') * 1.5, self.first_size(scaled, 'two'), delta=0.05)

    def test_larger_text_takes_more_pages_and_splits_across_them(self):
        body = f'<section key="long">{self.lines(100)}</section><section key="end">{self.lines(1, "end")}</section>'
        plain, plain_pages = self.build(body)
        larger, larger_pages = self.build(body, layout={'long': {'font_scale': 1.5}})
        self.assertGreater(len(larger_pages), len(plain_pages))
        self.assertEqual(len(larger_pages), self.section(larger, 'long')['end_page'])
        text = ''.join(larger_pages)
        for n in range(100):
            self.assertIn(f'line {n}\n', text)

    def test_a_font_scale_of_one_prints_as_no_layout(self):
        body = f'<section key="a">{self.lines(3)}</section>'
        _, plain = self.build(body)
        _, same = self.build(body, layout={'a': {'font_scale': 1}})
        self.assertEqual(plain, same)

    def test_a_row_taller_than_a_page_carries_on_over_the_next(self):
        # One row ReportLab can't split: it used to stop the whole print with a LayoutError.
        text = ' '.join(f'word{n}' for n in range(900))
        body = ('<style>ruled { line_below:1; }</style><section key="t"><table><tr><td width="40%">before</td><td/></tr>'
                f'<tr class="ruled"><td user_html="true"><![CDATA[{text}]]></td><td>right</td></tr>'
                '<tr><td colspan="2">after</td></tr></table></section>')
        for scale in (1, 1.4, 2):
            report, pdf = self.build_bytes(body, layout={'t': {'font_scale': scale}})
            with fitz.open('pdf', pdf) as document:
                words = [word[4] for page in document for word in page.get_text('words')]
                bottoms = [word[3] for page in document for word in page.get_text('words')]
                height = document[0].rect.height
                rules = sum(1 for page in document for drawing in page.get_drawings())
            self.assertGreater(report.layout_report['pages'], 1)
            # Every word once and in order, none off the paper, and the row's line under its last part only.
            self.assertEqual([f'word{n}' for n in range(900)], [word for word in words if word.startswith('word')])
            self.assertEqual(1, words.count('right'))
            self.assertEqual('after', words[-1])
            self.assertLess(max(bottoms), height)
            self.assertEqual(1, rules)

    def test_a_tall_continuation_row_carries_on_too(self):
        # A long cell already cut into rows (overflow_gt_height), one of those still taller than a page.
        text = 'start<br/>' + ' '.join(f'word{n}' for n in range(900)) + '<br/>finish'
        body = ('<section key="t"><table><header><tr><td width="40%">Heading</td><td/></tr></header>'
                f'<tr><td overflow_gt_height="5" user_html="true"><![CDATA[{text}]]></td><td>right</td></tr>'
                '</table></section>')
        for scale in (1, 1.4):
            _, pdf = self.build_bytes(body, layout={'t': {'font_scale': scale}})
            with fitz.open('pdf', pdf) as document:
                words = [word[4] for page in document for word in page.get_text('words')]
            self.assertEqual([f'word{n}' for n in range(900)], [word for word in words if word.startswith('word')])
            self.assertIn('finish', words)

    def test_a_tall_row_with_a_column_span_keeps_its_span(self):
        text = ' '.join(f'word{n}' for n in range(2500))
        body = (f'<section key="t"><table><tr><td width="20%">a</td><td>b</td></tr>'
                f'<tr><td colspan="2" user_html="true"><![CDATA[{text}]]></td></tr></table></section>')
        _, pdf = self.build_bytes(body)
        with fitz.open('pdf', pdf) as document:
            words = [w for page in document for w in page.get_text('words') if w[4].startswith('word')]
            widths = [max(w[2] for w in page.get_text('words')) for page in list(document)[1:3]]  # it starts on page 2
        self.assertEqual(2500, len(words))
        self.assertAlmostEqual(widths[0], widths[1], delta=30)

    def keep(self, before, rows, as_table=False):
        kept = self.lines(rows, 'kept')
        if as_table:
            kept = '<table>' + ''.join(f'<tr><td>kept {n}</td></tr>' for n in range(rows)) + '</table>'
        body = (f'<section key="a">{self.lines(before)}</section><section key="b">{kept}</section>'
                f'<section key="c">{self.lines(1, "end")}</section>')
        report, pages = self.build(body, layout={'b': {'keep': True}})
        for n in range(rows):  # nothing is ever lost
            self.assertEqual(1, ''.join(pages).split('\n').count(f'kept {n}'), n)
        return self.section(report, 'b'), report

    def test_keep_leaves_a_section_that_fits_as_it_is(self):
        section, _ = self.keep(5, 5)
        self.assertEqual({'fit': 1}, section['kept'])

    def test_keep_shrinks_a_section_that_nearly_fits_on_to_its_page(self):
        for as_table, before, rows in ((False, 45, 28), (True, 45, 18)):
            section, _ = self.keep(before, rows, as_table)
            self.assertEqual((1, 1), (section['page'], section['end_page']))
            self.assertLess(section['kept']['fit'], 1)
            self.assertGreaterEqual(section['kept']['fit'], 0.85)

    def test_keep_flows_a_section_that_is_too_tall_and_says_by_how_much(self):
        for as_table in (False, True):
            section, _ = self.keep(45, 90, as_table)
            self.assertEqual(1, section['page'])
            self.assertGreater(section['end_page'], 1)
            self.assertGreater(section['kept']['short_mm'], 0)

    def test_keep_moves_on_a_section_whose_first_block_cannot_start(self):
        body = (f'<section key="a">{self.lines(62)}</section>'
                f'<section key="b"><spacer style="height:60"/><p>kept</p></section>')
        report, pages = self.build(body, layout={'b': {'keep': True}})
        self.assertEqual(2, self.section(report, 'b')['page'])
        self.assertIn('kept', pages[1])

    def test_a_bad_layout_still_prints(self):
        body = f'<section key="a">{self.lines(3)}</section>'
        for layout in ({'a': 'x'}, {'a': {'page_break': 'yes', 'space_above': 'lots'}}, {'a': {'space_above': 1e9}},
                       {'a': {'font_scale': 'big'}}, {'a': {'font_scale': 0}},
                       {'a': {'font_scale': float('nan')}}, {'a': {'font_scale': 1e9}}, 'nonsense'):
            report, pages = self.build(body, layout=layout if isinstance(layout, dict) else None)
            self.assertEqual(1, report.layout_report['pages'])

    def test_a_repeated_key_is_numbered(self):
        body = f'<section key="a">{self.lines(1)}</section><section key="a">{self.lines(1, "b")}</section>'
        report, _ = self.build(body)
        self.assertEqual(['a', 'a#2'], [s['key'] for s in report.layout_report['sections']])

    def test_an_empty_section_is_left_out(self):
        body = f'<section key="a">{self.lines(1)}</section><section key="empty"></section>'
        report, _ = self.build(body)
        self.assertEqual(['a'], [s['key'] for s in report.layout_report['sections']])

    def test_labels_and_flags_are_reported(self):
        body = f'<section key="items" label="Your items" split="true">{self.lines(1)}</section>'
        report, _ = self.build(body)
        self.assertEqual({'key': 'items', 'label': 'Your items', 'split': True, 'break': False},
                         {k: self.section(report, 'items')[k] for k in ('key', 'label', 'split', 'break')})
