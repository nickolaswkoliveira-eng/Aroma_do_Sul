import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from utils import theme

APP_FILE = str(Path(__file__).resolve().parents[1] / "app.py")


def _browser(cookie=None, native="dark"):
    cookies = {theme.THEME_COOKIE: cookie} if cookie else {}
    context = SimpleNamespace(cookies=cookies, theme=SimpleNamespace(type=native), headers={})
    return patch("streamlit.context", context)


def _run(page="Início"):
    app = AppTest.from_file(APP_FILE, default_timeout=30)
    app.session_state["active_page"] = page
    return app.run()


def _uses_dark_css(app) -> bool:
    return any("TEMA NOTURNO" in element.value for element in app.markdown)


class ThemeTests(unittest.TestCase):
    def test_preference_defaults_to_dark_and_ignores_unknown_cookie(self):
        for cookie, expected in ((None, theme.DARK), ("xyz", theme.DARK), ("claro", theme.LIGHT), ("auto", theme.AUTO)):
            with self.subTest(cookie=cookie), _browser(cookie):
                self.assertEqual(theme.theme_preference(), expected)

    def test_automatic_follows_the_native_theme(self):
        with _browser("auto", native="light"):
            self.assertFalse(theme.app_is_dark())
        with _browser("auto", native="dark"):
            self.assertTrue(theme.app_is_dark())

    def test_light_app_keeps_kitchen_dark_until_turned_off(self):
        with _browser("claro", native="light"):
            self.assertFalse(_uses_dark_css(_run()))
            kitchen = _run("Cozinha")
            self.assertTrue(_uses_dark_css(kitchen))
            kitchen.toggle(key="kitchen.dark").set_value(False).run()
            self.assertFalse(_uses_dark_css(kitchen))
            self.assertEqual(len(kitchen.exception), 0)

    def test_selector_is_locked_while_an_order_is_being_built(self):
        with _browser("claro", native="light"):
            app = _run()
            self.assertFalse(app.segmented_control(key="theme_selector").disabled)
            app.session_state["cart"] = {"1": {"product_id": 1, "quantity": 1}}
            app.run()
            self.assertTrue(app.segmented_control(key="theme_selector").disabled)

    def test_theme_change_flags_the_rerun_and_reload_waits_behind_a_veil(self):
        def _app():
            import streamlit as st

            from utils.theme import THEME_CHANGED_KEY, request_theme, sync_browser_theme

            if st.button("Trocar", key="swap"):
                request_theme("Claro")
            st.text(f"FLAG:{st.session_state.get(THEME_CHANGED_KEY, False)}")
            sync_browser_theme()

        app = AppTest.from_function(_app).run()
        app.button(key="swap").click().run()
        self.assertIn("FLAG:True", [element.value for element in app.text])
        self.assertEqual(app.query_params["tema"], "claro")
        script = "\n".join(element.proto.body for element in app.get("html"))
        self.assertIn("theme-veil", script)
        self.assertIn("setTimeout(() => window.location.reload()", script)

    def test_login_cookie_is_written_in_the_main_document(self):
        def _app():
            from utils.auth_cookie import write_session_cookie

            write_session_cookie("abc123")

        app = AppTest.from_function(_app).run()
        bodies = [element.proto.body for element in app.get("html")]
        self.assertTrue(any("document.cookie" in body and "abc123" in body for body in bodies))
        self.assertEqual(len(app.exception), 0)


if __name__ == "__main__":
    unittest.main()