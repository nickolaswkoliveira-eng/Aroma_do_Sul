import unittest
from pathlib import Path

from streamlit.testing.v1 import AppTest

from utils.session_state import RESET_SESSION_ON_RERUN


class AppStateTests(unittest.TestCase):
    def test_order_filter_survives_card_navigation(self):
        app_file = Path(__file__).resolve().parents[1] / "app.py"
        app = AppTest.from_file(str(app_file), default_timeout=30).run()
        app.session_state["active_page"] = "Pedidos"
        app.run()
        app.selectbox(key="orders.category").select("Todas").run()
        app.text_input(key="orders.customer_name").set_value("Ana").run()
        app.session_state["active_page"] = "Início"
        app.run()
        app.session_state["active_page"] = "Pedidos"
        app.run()
        self.assertEqual(app.selectbox(key="orders.category").value, "Todas")
        self.assertEqual(app.text_input(key="orders.customer_name").value, "Ana")
        self.assertEqual(len(app.exception), 0)

    def test_quick_service_mode_locks_target_table(self):
        app_file = Path(__file__).resolve().parents[1] / "app.py"
        app = AppTest.from_file(str(app_file), default_timeout=30)
        app.query_params["pagina"] = "Pedidos"
        app.query_params["acesso"] = "atendimento"
        app.query_params["mesa"] = "02"
        app.run()
        titles = "\n".join(element.value for element in app.title)
        self.assertIn("Novo pedido · Mesa 02", titles)
        self.assertEqual(app.session_state["active_page"], "Pedidos")
        self.assertEqual(len(app.exception), 0)

    def test_last_report_survives_navigation(self):
        app_file = Path(__file__).resolve().parents[1] / "app.py"
        app = AppTest.from_file(str(app_file), default_timeout=30).run()
        app.session_state["active_page"] = "Relatórios"
        app.run()
        app.segmented_control(key="reports.picker").set_value("Produtos").run()
        app.session_state["active_page"] = "Início"
        app.run()
        app.session_state["active_page"] = "Relatórios"
        app.run()
        self.assertEqual(app.session_state["report_section"], "Produtos")
        self.assertEqual(len(app.exception), 0)

    def test_every_report_renders_without_errors(self):
        app_file = Path(__file__).resolve().parents[1] / "app.py"
        app = AppTest.from_file(str(app_file), default_timeout=30).run()
        app.session_state["active_page"] = "Relatórios"
        app.run()
        for report in ("Vendas", "Produtos", "Horários", "Caixa", "Estoque", "Financeiro", "DRE"):
            app.segmented_control(key="reports.picker").set_value(report).run()
            self.assertEqual(app.session_state["report_section"], report)
            self.assertEqual(len(app.exception), 0, f"Relatório {report}: {[e.value for e in app.exception]}")

    def test_sales_report_has_a_single_period_control(self):
        app_file = Path(__file__).resolve().parents[1] / "app.py"
        app = AppTest.from_file(str(app_file), default_timeout=30).run()
        app.session_state["active_page"] = "Relatórios"
        app.run()
        labels = [control.label for control in app.segmented_control]
        self.assertEqual(labels.count("Período"), 1)
        self.assertEqual(len(app.date_input), 0)
        self.assertEqual(len(app.exception), 0)

    def test_home_displays_fast_operational_summary(self):
        app_file = Path(__file__).resolve().parents[1] / "app.py"
        app = AppTest.from_file(str(app_file), default_timeout=30).run()
        metric_labels = [metric.label for metric in app.metric]
        self.assertEqual(
            metric_labels,
            ["Recebido hoje", "Pedidos em andamento", "Caixa", "Estoque crítico"],
        )
        visible_text = "\n".join(element.value for element in app.markdown)
        section_titles = [element.value for element in app.subheader]
        self.assertIn("Central de operação", visible_text)
        self.assertIn('<div class="home-ambient">', visible_text)          # vapor de fundo: só no Início
        app.session_state["active_page"] = "Cozinha"
        app.run()
        self.assertNotIn('<div class="home-ambient">', "\n".join(element.value for element in app.markdown))
        self.assertIn("Resumo rápido", section_titles)
        self.assertEqual(len(app.exception), 0)

    def test_mobile_navigation_opens_authorized_module(self):
        app_file = Path(__file__).resolve().parents[1] / "app.py"
        app = AppTest.from_file(str(app_file), default_timeout=30).run()
        app.button(key="bnav_Pedidos").click().run()
        self.assertEqual(app.session_state["active_page"], "Pedidos")
        self.assertEqual(len(app.exception), 0)

    def test_single_navigation_highlights_active_module(self):
        app_file = Path(__file__).resolve().parents[1] / "app.py"
        app = AppTest.from_file(str(app_file), default_timeout=30).run()
        keys = {button.key for button in app.button}
        self.assertFalse(any(str(key).startswith(("nav_", "navmore_")) for key in keys))  # sem menu duplicado
        app.button(key="bnav_Cozinha").click().run()
        self.assertEqual(app.session_state["active_page"], "Cozinha")
        keys = {button.key for button in app.button}
        self.assertIn("bnav_active_Cozinha", keys)
        self.assertNotIn("bnav_Cozinha", keys)
        app.session_state["active_page"] = "Caixa"                        # módulo que fica dentro de "Mais"
        app.run()
        self.assertIn("bnavmore_active_Caixa", {button.key for button in app.button})
        self.assertEqual(len(app.exception), 0)

    def test_home_action_opens_module_with_single_click(self):
        app_file = Path(__file__).resolve().parents[1] / "app.py"
        app = AppTest.from_file(str(app_file), default_timeout=30).run()
        app.button(key="home_action_Pedidos").click().run()
        self.assertEqual(app.session_state["active_page"], "Pedidos")
        titles = [element.value for element in app.title]
        self.assertIn("Pedidos", titles)
        self.assertEqual(len(app.exception), 0)

    def test_home_has_no_duplicate_module_shortcuts(self):
        app_file = Path(__file__).resolve().parents[1] / "app.py"
        app = AppTest.from_file(str(app_file), default_timeout=30).run()
        keys = [button.key for button in app.button]
        self.assertEqual(len(keys), len(set(keys)))
        for removed in ("home_action_Comandas", "home_action_Cozinha", "home_action_Caixa", "home_action_Estoque"):
            self.assertNotIn(removed, keys)
        app.button(key="home_kpi_Caixa").click().run()
        self.assertEqual(app.session_state["active_page"], "Caixa")
        self.assertEqual(len(app.exception), 0)

    def test_logout_reset_clears_session_values_on_next_run(self):
        app_file = Path(__file__).resolve().parents[1] / "app.py"
        app = AppTest.from_file(str(app_file), default_timeout=30).run()
        app.session_state["private_widget"] = "old value"
        app.session_state[RESET_SESSION_ON_RERUN] = True
        app.run()
        self.assertNotIn("private_widget", app.session_state)
        self.assertEqual(len(app.exception), 0)

    def test_management_dashboard_renders_compact_sections(self):
        app_file = Path(__file__).resolve().parents[1] / "app.py"
        app = AppTest.from_file(str(app_file), default_timeout=30).run()
        app.session_state["active_page"] = "Visão geral"
        app.run()
        section_titles = "\n".join(element.value for element in app.subheader)
        self.assertIn("Resumo do dia", section_titles)
        self.assertIn("CMV", section_titles)
        self.assertIn("Atenção hoje", section_titles)
        self.assertNotIn("Resumo de hoje", section_titles)
        self.assertEqual(len(app.exception), 0)

    def test_settings_displays_operational_database_backup_status(self):
        app_file = Path(__file__).resolve().parents[1] / "app.py"
        app = AppTest.from_file(str(app_file), default_timeout=30).run()
        app.session_state["active_page"] = "Configurações"
        app.run()
        section_titles = [element.value for element in app.subheader]
        self.assertIn("Proteção do banco de dados", section_titles)
        self.assertTrue(any(
            element.label == "Preparar backup atual para download"
            for element in app.button
        ))
        self.assertEqual(len(app.exception), 0)

    def test_kitchen_tv_mode_uses_expanded_layout(self):
        app_file = Path(__file__).resolve().parents[1] / "app.py"
        app = AppTest.from_file(str(app_file), default_timeout=30).run()
        app.session_state["active_page"] = "Cozinha"
        app.run()
        app.toggle(key="kitchen.tv_mode").set_value(True).run()
        self.assertTrue(app.session_state["kitchen.tv_mode"])
        self.assertTrue(any(
            "st-key-top_navigation_mobile" in element.value for element in app.markdown
        ))
        # No Modo TV as preferências somem; sobra só o botão de sair.
        toggle_keys = {toggle.key for toggle in app.toggle}
        self.assertNotIn("kitchen.sound", toggle_keys)
        app.run()                                            # continua no Modo TV no rerun seguinte
        self.assertTrue(any(title.value.startswith("Modo TV") for title in app.title))
        app.button(key="kitchen.tv_exit").click().run()
        self.assertFalse(app.session_state["kitchen.tv_mode"])
        self.assertIn("kitchen.sound", {toggle.key for toggle in app.toggle})
        self.assertEqual(len(app.exception), 0)


if __name__ == "__main__":
    unittest.main()
