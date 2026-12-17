import pathlib
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from PIL import Image
from tkinterdnd2 import TkinterDnD

from descreen import descreen
from descreen_gui import (
    ANCHORS, DescreenApp, FilterSettings, a4_box, export_image, filter_region, main,
)


class ImageWorkflowTests(unittest.TestCase):
    def test_exact_a4_ratio_and_corner_alignment(self):
        for landscape in (False, True):
            for anchor in ANCHORS:
                with self.subTest(landscape=landscape, anchor=anchor):
                    width, height = 1001, 1503
                    x0, y0, x1, y1 = a4_box((width, height), landscape, anchor)
                    rw, rh = (99, 70) if landscape else (70, 99)
                    self.assertEqual((x1 - x0) * rh, (y1 - y0) * rw)
                    self.assertEqual((x1 - x0) // rw, min(width // rw, height // rh))
                    self.assertEqual(x1 if anchor.endswith("right") else x0,
                                     width if anchor.endswith("right") else 0)
                    self.assertEqual(y1 if anchor.startswith("Bottom") else y0,
                                     height if anchor.startswith("Bottom") else 0)
        with self.assertRaises(ValueError):
            a4_box((60, 60), False, "Top left")

    def test_invalid_filter_settings(self):
        factories = (
            lambda: FilterSettings(dpi=0), lambda: FilterSettings(sigma=-1),
            lambda: FilterSettings(edge_thr=0), lambda: FilterSettings(sharpen=-1),
            lambda: FilterSettings(lpi=float("nan")),
            lambda: FilterSettings(sharp_radius=float("inf")),
            lambda: FilterSettings(levels=(200, 60)),
            lambda: FilterSettings(levels=(0, 256)),
            lambda: FilterSettings(levels=(1, 1)),
        )
        for index, factory in enumerate(factories):
            with self.subTest(case=index), self.assertRaises(ValueError):
                factory()

    def test_region_matches_full_image_filter_including_edges(self):
        pixels = np.random.default_rng(42).integers(0, 256, (240, 280, 3), dtype=np.uint8)
        image = Image.fromarray(pixels)
        for settings in (FilterSettings(lpi=170), FilterSettings(sigma=2.3, sharp_radius=3,
                                                               levels=(20, 230))):
            options, _ = settings.resolve(image)
            full = descreen(image, **options)
            for box in ((100, 100, 150, 140), (0, 0, 45, 50), (240, 200, 280, 240)):
                with self.subTest(settings=settings, box=box):
                    region, _ = filter_region(image, box, settings)
                    np.testing.assert_array_equal(np.asarray(region), np.asarray(full.crop(box)))

    def test_auto_detection_uses_whole_working_image(self):
        image = Image.new("RGB", (256, 320), "white")
        with patch("descreen_gui.detect_lpi", return_value=175) as detect:
            filter_region(image, (80, 90, 100, 110), FilterSettings())
        self.assertEqual(detect.call_args.args[0].shape, (320, 256))
        with patch("descreen_gui.detect_lpi", return_value=None):
            _, note = filter_region(image, (80, 90, 100, 110), FilterSettings())
            self.assertIn("assuming 150 lpi", note)

    def test_export_preserves_size_dpi_and_filtered_pixels(self):
        image = Image.new("RGB", (70, 99), (100, 130, 170))
        settings = FilterSettings(dpi=300, sigma=1.5, levels=(20, 230))
        options, _ = settings.resolve(image)
        expected = np.asarray(descreen(image, **options))
        with tempfile.TemporaryDirectory() as directory:
            for extension in (".png", ".tif", ".jpg"):
                path = pathlib.Path(directory) / f"result{extension}"
                export_image(image, settings, path)
                with Image.open(path) as result:
                    self.assertEqual(result.size, image.size)
                    self.assertAlmostEqual(result.info["dpi"][0], 300, delta=0.1)
                    if extension != ".jpg":
                        np.testing.assert_array_equal(np.asarray(result), expected)

    def test_export_auto_levels_stretches_filtered_not_source_pixels(self):
        image = Image.new("RGB", (4, 4), (0, 100, 255))
        filtered = Image.new("RGB", image.size, (50, 100, 200))
        settings = FilterSettings(dpi=300, sigma=1.5)
        with tempfile.TemporaryDirectory() as directory:
            for extension in (".png", ".tif"):
                with self.subTest(extension=extension):
                    path = pathlib.Path(directory) / f"result_autoLevels{extension}"
                    with patch("descreen_gui.descreen", return_value=filtered) as filter_mock:
                        export_image(image, settings, path, auto_levels=True)
                    filter_mock.assert_called_once()
                    self.assertIs(filter_mock.call_args.args[0], image)
                    with Image.open(path) as result:
                        self.assertEqual(result.size, image.size)
                        self.assertAlmostEqual(result.info["dpi"][0], 300, delta=0.1)
                        np.testing.assert_array_equal(
                            np.asarray(result),
                            np.full((4, 4, 3), (0, 85, 255), dtype=np.uint8))

    def test_export_auto_levels_preserves_uniform_filtered_image(self):
        image = Image.new("RGB", (4, 4), (100, 100, 100))
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / "uniform_autoLevels.png"
            note = export_image(image, FilterSettings(sigma=1.5), path, auto_levels=True)
            with Image.open(path) as result:
                np.testing.assert_array_equal(np.asarray(result), np.asarray(image))
            self.assertIn("uniform", note)

    def test_incompatible_drag_drop_reports_actionable_error(self):
        with patch("descreen_gui.TkinterDnD.Tk", side_effect=RuntimeError("Cannot load tkdnd")), \
                patch("descreen_gui.messagebox.showerror") as error, \
                self.assertRaises(SystemExit) as exit_context:
            main()
        self.assertEqual(exit_context.exception.code, 1)
        self.assertIn("uv sync --locked", error.call_args.args[1])
        self.assertIn("x64 Python", error.call_args.args[1])


class DesktopTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = TkinterDnD.Tk()
        self.root.withdraw()
        self.app = DescreenApp(self.root)
        pixels = np.random.default_rng(1).integers(0, 256, (320, 256, 3), dtype=np.uint8)
        self.path = pathlib.Path(self.directory.name) / "scan with spaces.png"
        Image.fromarray(pixels).save(self.path, dpi=(300, 300))
        self.app.load(self.path)
        self.root.update()

    def tearDown(self):
        if self.app.future is not None:
            self.app.future.result(timeout=30)
            self.wait_for_worker()
        self.app.close()
        self.directory.cleanup()

    def wait_for_worker(self):
        deadline = time.monotonic() + 30
        while self.app.future is not None and time.monotonic() < deadline:
            self.root.update()
            time.sleep(0.01)
        self.assertIsNone(self.app.future, "Background operation did not complete")

    def test_rotate_crop_reset_and_drop(self):
        original = np.asarray(self.app.image).copy()
        self.app.rotate()
        np.testing.assert_array_equal(np.asarray(self.app.image), original[::-1, ::-1])
        self.app.rotate()
        np.testing.assert_array_equal(np.asarray(self.app.image), original)
        self.app.anchor.set("Bottom right")
        self.app.crop_a4()
        assert self.app.image is not None
        self.assertEqual(self.app.image.size, (210, 297))
        np.testing.assert_array_equal(np.asarray(self.app.image), original[23:, 46:])
        self.app.reset()
        np.testing.assert_array_equal(np.asarray(self.app.image), original)
        self.app._drop(SimpleNamespace(data=self.root.tk.call("list", str(self.path))))
        self.assertEqual(self.app.path, self.path)

    def test_visible_window_renders_both_zoom_previews(self):
        self.root.deiconify()
        self.root.update()
        self.assertGreater(self.app.overview.winfo_width(), 100)
        self.app.values["sigma"].set("1.5")
        self.app.update_preview()
        self.wait_for_worker()
        self.assertIsNotNone(self.app.preview)
        for zoom in ("Fit", "100%", "200%", "400%"):
            self.app.zoom.set(zoom)
            self.app.draw_details()
            self.root.update()
            for canvas in self.app.detail_canvases:
                self.assertGreater(canvas.winfo_width(), 100)
                self.assertEqual(len(canvas.find_all()), 1)
                self.assertEqual(canvas.type(canvas.find_all()[0]), "image")
        assert self.app.overview_bounds is not None
        self.assertGreater(self.app.overview_bounds[2], 100)

    def test_quarter_turn_buttons_preserve_pixels_and_reset_preview(self):
        original = np.asarray(self.app.image).copy()
        buttons = {control.cget("text"): control for control in self.app.controls
                   if control.winfo_class() == "TButton"}
        for label, turns in (("Rotate 90 CW", -1), ("Rotate 90 CCW", 1)):
            with self.subTest(direction=label):
                self.app.reset()
                self.app.preview = self.app.image
                buttons[label].invoke()
                assert self.app.image is not None
                self.assertEqual(self.app.image.size, (320, 256))
                np.testing.assert_array_equal(np.asarray(self.app.image),
                                              np.rot90(original, turns))
                self.assertIsNone(self.app.preview)
                assert self.app.selection is not None
                x0, y0, x1, y1 = self.app.selection
                self.assertTrue(0 <= x0 < x1 <= 320)
                self.assertTrue(0 <= y0 < y1 <= 256)
        buttons["Rotate 90 CW"].invoke()
        np.testing.assert_array_equal(np.asarray(self.app.image), original)

    def test_auto_levels_button_stretches_shared_rgb_range_and_can_reset(self):
        pixels = np.array([[(50, 100, 150), (100, 150, 200)],
                           [(75, 125, 175), (50, 125, 200)]], dtype=np.uint8)
        self.app.source = Image.fromarray(pixels)
        self.app.reset()
        self.app.preview = self.app.image
        button = next(control for control in self.app.controls
                      if control.winfo_class() == "TButton"
                      and control.cget("text") == "Auto levels")
        button.invoke()
        expected = np.array([[(0, 85, 170), (85, 170, 255)],
                             [(42, 128, 212), (0, 128, 255)]], dtype=np.uint8)
        np.testing.assert_array_equal(np.asarray(self.app.image), expected)
        self.assertIsNone(self.app.preview)
        self.assertIn("50 -> 0, 200 -> 255", self.app.status.get())
        button.invoke()
        np.testing.assert_array_equal(np.asarray(self.app.image), expected)
        self.app.reset()
        np.testing.assert_array_equal(np.asarray(self.app.image), pixels)

    def test_auto_levels_uses_cropped_image_and_handles_uniform_images(self):
        self.app.image = Image.new("RGB", (72, 99), (0, 255, 0))
        self.app.image.paste(Image.new("RGB", (70, 99), (50, 100, 200)), (0, 0))
        self.app.crop_a4()
        self.app.auto_levels()
        self.assertEqual(self.app.image.getpixel((0, 0)), (0, 85, 255))
        for value in (0, 100, 255):
            with self.subTest(value=value):
                self.app.image = Image.new("RGB", (2, 2), (value,) * 3)
                self.app.auto_levels()
                self.assertEqual(self.app.image.getpixel((0, 0)), (value,) * 3)
                self.assertIn("uniform", self.app.status.get())

    def test_selection_preview_invalidation_and_full_export(self):
        self.app.overview_bounds = (10, 20, 256, 320)
        self.app._start_selection(SimpleNamespace(x=110, y=140))
        self.app._move_selection(SimpleNamespace(x=50, y=70))
        self.assertEqual(self.app.selection, (40, 50, 100, 120))
        with patch("descreen_gui.messagebox.showerror") as error:
            self.app._end_selection(SimpleNamespace(x=50, y=70))
            self.assertIsNotNone(self.app.future)
            self.assertEqual(str(self.app.controls[0].cget("state")), "disabled")
            self.wait_for_worker()
            error.assert_not_called()
        assert self.app.preview is not None
        self.assertEqual(self.app.preview.size, (60, 70))
        self.assertEqual(str(self.app.controls[0].cget("state")), "normal")
        for zoom in ("Fit", "100%", "200%", "400%"):
            self.app.zoom.set(zoom)
            self.app.draw_details()
        self.app.values["sharpen"].set("2")
        self.assertIsNone(self.app.preview)
        output = pathlib.Path(self.directory.name) / "filtered.png"
        with patch("descreen_gui.filedialog.asksaveasfilename", return_value=str(output)):
            self.app.save()
            self.wait_for_worker()
        with Image.open(output) as result:
            self.assertEqual(result.size, (256, 320))
        self.assertIn("Saved", self.app.status.get())

    def test_save_filtered_and_auto_levels_button(self):
        original = np.asarray(self.app.image).copy()
        self.app.values["sigma"].set("1.5")
        self.app.preview = self.app.image
        preview = self.app.preview
        output = pathlib.Path(self.directory.name) / "scan with spaces_descreened_autoLevels.png"
        button = next(control for control in self.app.controls
                      if control.winfo_class() == "TButton"
                      and control.cget("text") == "Save filtered and auto levels")
        with patch("descreen_gui.filedialog.asksaveasfilename",
                   return_value=str(output)) as dialog, \
                patch("descreen_gui.messagebox.showerror") as error:
            button.invoke()
            self.assertEqual(dialog.call_args.kwargs["initialfile"],
                             "scan with spaces_descreened_autoLevels.png")
            self.wait_for_worker()
            error.assert_not_called()
        with Image.open(output) as result:
            pixels = np.asarray(result)
            self.assertEqual(int(pixels.min()), 0)
            self.assertEqual(int(pixels.max()), 255)
        np.testing.assert_array_equal(np.asarray(self.app.image), original)
        self.assertIs(self.app.preview, preview)
        self.assertIn("Auto levels applied", self.app.status.get())

    def test_validation_worker_errors_and_original_file_protection(self):
        self.app.values["black"].set("30")
        with self.assertRaisesRegex(ValueError, "both"):
            self.app.settings()
        self.app.values["black"].set("")
        with patch("descreen_gui.filedialog.asksaveasfilename", return_value=str(self.path)), \
                patch("descreen_gui.messagebox.showerror") as error:
            self.app.save()
            error.assert_called_once()
            self.assertIsNone(self.app.future)
        with patch("descreen_gui.filter_region", side_effect=ValueError("test failure")), \
                patch("descreen_gui.messagebox.showerror") as error:
            self.app.update_preview()
            self.wait_for_worker()
            error.assert_called_once()
            self.assertIn("test failure", self.app.status.get())
            self.assertEqual(str(self.app.controls[0].cget("state")), "normal")


if __name__ == "__main__":
    unittest.main()
