from sqlalchemy import func, select
from sqlalchemy.orm import Session
import pandas as pd
import streamlit as st
from pandas.io.formats.style import Styler

from components.layout import confirm_action, flash, metric_card, section_heading, show_flash
from database.connection import get_session
from models.entities import Addon, Category, Product, Purchase, RecipeItem, Stock, StockMovement
from services.stations import station_names
from services.domain import (
    KIND_PREPARED, KIND_READY, KIND_SUPPLY, audit, classify_products, move_stock, purchase_recommendations,
    register_purchase, stock_level, weighted_average_cost,
)
from utils.clock import local_today
from utils.formatting import currency, date_time, quantity
from utils.theme import is_dark
from utils.session_state import (
    persist_value, persistent_checkbox, persistent_number_input, persistent_segmented_control,
    persistent_selectbox, persistent_text_input,
)


@st.fragment
def _render_recipe_tab() -> None:
    session = get_session()
    try:
        _render_recipe_content(session)
    finally:
        session.close()


def _usable_ingredients(session: Session, products: list[Product]) -> list[Product]:
    """Ingredientes que a baixa consegue debitar: tudo, menos produto PREPARADO sem saldo próprio.

    A baixa desce um único nível da ficha e debita o Stock do ingrediente; um preparado sem Stock
    (o cadastro não cria) bloqueava a venda do produto com "Estoque insuficiente" para sempre.
    """
    kinds = classify_products(session, products)
    with_stock = set(session.scalars(select(Stock.product_id)).all())
    return [product for product in products if kinds[product.id] != KIND_PREPARED or product.id in with_stock]


def _render_recipe_content(session: Session) -> None:
    show_flash()  # o fragmento recarrega sozinho; o aviso do app.py só sairia no próximo rerun completo
    sellable = session.scalars(select(Product).where(Product.sale_price > 0).order_by(Product.name)).all()
    active_products = session.scalars(select(Product).where(Product.active.is_(True)).order_by(Product.name)).all()
    ingredient_products = _usable_ingredients(session, active_products)
    if not sellable or not ingredient_products:
        st.info("Cadastre produtos vendáveis e insumos antes de montar fichas técnicas.")
        return
    sellable_by_id = {product.id: product for product in sellable}
    ingredients_by_id = {product.id: product for product in ingredient_products}
    sold_product_id = persistent_selectbox("Produto vendido", list(sellable_by_id),
                                           key="inventory.recipe.product", default=sellable[0].id,
                                           format_func=lambda value: f"{sellable_by_id[value].code} · {sellable_by_id[value].name}")
    sold_product = sellable_by_id[sold_product_id]
    if sold_product.requires_preparation is False:
        st.info(f"{sold_product.name} está cadastrado como **pronto para venda**: sai direto do estoque, sem cozinha "
                "e sem ficha técnica. Para usar ficha técnica, altere para \"Preparado na hora\" em Produtos > Editar.")
        return
    responsible = st.session_state.get("acting_user", "SISTEMA_HOMOLOGACAO")
    recipes = session.scalars(select(RecipeItem).where(RecipeItem.product_id == sold_product.id)
                              .order_by(RecipeItem.id)).all()
    st.markdown(f"**Ingredientes de {sold_product.name}**")
    recipe_cost = 0.0
    shown = 0
    for recipe in recipes:
        ingredient = ingredients_by_id.get(recipe.ingredient_id) or session.get(Product, recipe.ingredient_id)
        if ingredient is None:
            continue
        shown += 1
        recipe_cost += recipe.quantity * ingredient.cost_price
        first, second = st.columns([5, 1])
        first.write(f"{quantity(recipe.quantity)} {ingredient.unit} · {ingredient.name}")
        if ingredient.id not in ingredients_by_id and ingredient.active:  # ficha antiga com item preparado
            first.warning(f"{ingredient.name} é preparado na hora e não tem estoque próprio: enquanto estiver "
                          "nesta ficha, a venda será recusada. Remova e use os insumos dele.")
        if second.button("Remover", key=f"remove_recipe_{recipe.id}"):
            def _remove(recipe_id=recipe.id, product_name=sold_product.name, ingredient_name=ingredient.name) -> None:
                target = session.get(RecipeItem, recipe_id)
                if target is None:
                    raise ValueError("Este ingrediente já foi removido da ficha.")
                audit(session, "Item removido da ficha técnica", f"{product_name} · {ingredient_name}", responsible)
                session.delete(target)
                session.commit()
                flash(f"{ingredient_name} removido da ficha de {product_name}.", ":material/delete:")

            confirm_action(
                f"inventory.recipe.remove.{recipe.id}", "Remover ingrediente da ficha?",
                f"{quantity(recipe.quantity)} {ingredient.unit} de {ingredient.name} deixa de ser baixado a cada "
                f"{sold_product.name} vendido, e o custo estimado do produto muda.",
                _remove, confirm_label="Remover",
            )
    if shown:
        st.caption(f"Custo estimado por unidade: {currency(recipe_cost)} · preço de venda: {currency(sold_product.sale_price)}")
    else:
        st.info("Este produto ainda não tem ingredientes. Adicione abaixo; sem ficha técnica, a baixa é feita no próprio produto.")
    st.divider()
    st.markdown("**Adicionar ou ajustar ingrediente**")
    addable = [product for product in ingredient_products if product.id != sold_product.id]
    if not addable:
        st.info("Cadastre insumos para montar a ficha técnica.")
        return
    addable_by_id = {product.id: product for product in addable}
    ingredient_id = persistent_selectbox("Ingrediente consumido", list(addable_by_id),
                                         key="inventory.recipe.ingredient", default=addable[0].id,
                                         format_func=lambda value: f"{addable_by_id[value].name} · {addable_by_id[value].unit}")
    ingredient = addable_by_id[ingredient_id]
    recipe_quantity = persistent_number_input(f"Quantidade consumida por unidade vendida ({ingredient.unit})",
                                              key="inventory.recipe.quantity", default=1.0,
                                              min_value=0.001, step=0.1, format="%.3f")
    if st.button("Adicionar à ficha técnica", type="primary", key="inventory.recipe.submit"):
        recipe = session.scalar(select(RecipeItem).where(RecipeItem.product_id == sold_product.id,
                                                         RecipeItem.ingredient_id == ingredient.id))
        if recipe:
            recipe.quantity = recipe_quantity
        else:
            session.add(RecipeItem(product_id=sold_product.id, ingredient_id=ingredient.id, quantity=recipe_quantity))
        audit(session, "Ficha técnica atualizada",
              f"{sold_product.name}: {recipe_quantity:g} {ingredient.unit} {ingredient.name}", responsible)
        session.commit()
        flash("Ficha técnica atualizada.", ":material/edit_note:")  # st.toast se perdia no rerun
        st.rerun(scope="fragment")


KIND_CHOICES = {
    "Pronto para venda": (KIND_READY, "Água, refrigerante, chocolate… Sai direto do estoque e **não passa pela cozinha**."),
    "Preparado na hora": (KIND_PREPARED, "Café, lanche, sobremesa… Vai para a cozinha e baixa os ingredientes da **ficha técnica**."),
    "Insumo": (KIND_SUPPLY, "Ingrediente usado nas receitas (grão de café, leite, pão). **Não é vendido** direto."),
}
CODE_PREFIX = {KIND_READY: "PRT", KIND_PREPARED: "PRD", KIND_SUPPLY: "INS"}
UNITS = ["un", "kg", "g", "L", "ml", "fatia", "porção"]


def _next_product_code(session: Session, prefix: str) -> str:
    highest = 0
    for (code,) in session.execute(select(Product.code).where(Product.code.like(f"{prefix}%"))):
        digits = code[len(prefix):]
        if digits.isdigit():
            highest = max(highest, int(digits))
    return f"{prefix}{highest + 1:03d}"


def _product_name_error(session: Session, name: str, product_id: int | None = None) -> str | None:
    """Mesma regra no cadastro e na edição (a edição aceitava nome vazio ou repetido)."""
    if not name:
        return "Informe o nome."
    clash = select(Product.id).where(func.lower(Product.name) == name.lower())
    if product_id is not None:
        clash = clash.where(Product.id != product_id)
    if session.scalar(clash.limit(1)) is not None:
        return "Já existe um produto com esse nome."
    return None


def _render_category_form(session: Session, responsible: str) -> None:
    with st.expander("Cadastrar categoria"):
        category_name = persistent_text_input("Nome da categoria", key="inventory.category.new_name")
        if st.button("Adicionar categoria", key="inventory.category.submit"):
            if not category_name.strip():
                st.error("Informe o nome da categoria.")
            elif session.scalar(select(Category).where(Category.name == category_name.strip())):
                st.error("Esta categoria já existe.")
            else:
                session.add(Category(name=category_name.strip()))
                audit(session, "Categoria cadastrada", category_name.strip(), responsible)
                session.commit()
                flash("Categoria criada.", "🏷️")
                st.rerun()


def _render_product_registration(session: Session, categories: list[Category], responsible: str) -> None:
    """Cadastro em um passo: primeiro o tipo, depois só os campos que fazem sentido para ele."""
    choice = persistent_segmented_control("O que você vai cadastrar?", list(KIND_CHOICES),
                                          key="inventory.product.kind", default="Pronto para venda")
    kind, help_text = KIND_CHOICES[choice]
    st.caption(help_text)
    if not categories:
        st.warning("Cadastre uma categoria antes de cadastrar produtos.")
        return
    names = [category.name for category in categories]
    stations, _ = station_names(session)
    station_choice = None
    default_category = names.index("Insumos") if kind == KIND_SUPPLY and "Insumos" in names else 0
    with st.form(f"inventory.product.form.{kind}", clear_on_submit=True):
        name = st.text_input("Nome", placeholder={"Pronto": "Ex.: Água mineral 500 ml",
                                                  "Preparado": "Ex.: Café com leite",
                                                  "Insumo": "Ex.: Leite integral"}[kind])
        category_name = st.selectbox("Categoria", names, index=default_category)
        price = cost = initial = minimum = 0.0
        unit = "un"
        if kind in (KIND_READY, KIND_PREPARED):
            price = st.number_input("Preço de venda (R$)", min_value=0.0, step=0.5, format="%.2f")
        if kind == KIND_READY:
            cost_column, stock_column, minimum_column = st.columns(3)
            cost = cost_column.number_input("Custo (R$)", min_value=0.0, step=0.5, format="%.2f")
            initial = stock_column.number_input("Em estoque agora", min_value=0.0, step=1.0)
            minimum = minimum_column.number_input("Avisar quando restar", min_value=0.0, step=1.0)
        elif kind == KIND_SUPPLY:
            unit = st.selectbox("Unidade", UNITS)
            cost_column, stock_column, minimum_column = st.columns(3)
            cost = cost_column.number_input("Custo por unidade (R$)", min_value=0.0, step=0.5, format="%.2f")
            initial = stock_column.number_input("Em estoque agora", min_value=0.0, step=1.0)
            minimum = minimum_column.number_input("Avisar quando restar", min_value=0.0, step=1.0)
        else:
            st.caption("O custo é calculado pela ficha técnica; você monta os ingredientes logo depois.")
            if len(stations) > 1:
                station_choice = st.selectbox("Estação de preparo", list(stations.values()))
        with st.expander("Opções avançadas"):
            custom_code = st.text_input("Código (deixe em branco para gerar automaticamente)")
            if kind == KIND_READY:
                unit = st.selectbox("Unidade", UNITS, key=f"inventory.product.unit.{kind}")
        submitted = st.form_submit_button("Cadastrar", type="primary")
    if not submitted:
        return
    name, custom_code = name.strip(), custom_code.strip()
    name_error = _product_name_error(session, name)
    if name_error:
        st.error(name_error)
    elif kind != KIND_SUPPLY and price <= 0:
        st.error("Informe o preço de venda.")
    elif custom_code and session.scalar(select(Product.id).where(Product.code == custom_code)):
        st.error("Este código já está em uso.")
    else:
        category = next(item for item in categories if item.name == category_name)
        product = Product(
            code=custom_code or _next_product_code(session, CODE_PREFIX[kind]), name=name, category_id=category.id,
            unit=unit, cost_price=cost, sale_price=price,
            requires_preparation={KIND_READY: False, KIND_PREPARED: True, KIND_SUPPLY: None}[kind],
            station_id=next((sid for sid, label in stations.items() if label == station_choice), None),
        )
        session.add(product)
        session.flush()
        if kind != KIND_PREPARED:  # produto preparado baixa os ingredientes; só pronto e insumo têm saldo próprio
            session.add(Stock(product_id=product.id, quantity=initial, minimum_quantity=minimum))
            session.add(StockMovement(product_id=product.id, movement_type="Entrada", quantity=initial,
                                      reason="Saldo inicial do cadastro", responsible=responsible))
        audit(session, "Produto cadastrado", f"{product.code} · {name} ({kind})", responsible)
        session.commit()
        if kind == KIND_PREPARED:
            persist_value("inventory.recipe.product", product.id)
            st.session_state["inventory.recipe.product"] = product.id
            flash(f"{name} cadastrado. Agora monte os ingredientes na aba Ficha técnica.", ":material/edit_note:")
        else:
            flash(f"{name} cadastrado.", ":material/check_circle:")
        st.rerun()


def _render_product_edit(session: Session, categories: list[Category], responsible: str) -> None:
    products = session.scalars(select(Product).order_by(Product.name)).all()
    if not products:
        return
    categories_by_id = {category.id: category for category in categories}
    kinds = classify_products(session, products)
    by_id = {product.id: product for product in products}
    with st.expander("Editar produto, preço e estoque mínimo"):
        selected_id = persistent_selectbox(
            "Produto para editar", list(by_id), key="inventory.edit.product", default=products[0].id,
            format_func=lambda value: f"{by_id[value].name} · {kinds[value]}")
        product = by_id[selected_id]
        stock = session.scalar(select(Stock).where(Stock.product_id == product.id))
        key = f"inventory.edit.{product.id}"
        name = persistent_text_input("Nome", key=f"{key}.name", default=product.name)
        category_id = persistent_selectbox(
            "Categoria", list(categories_by_id), key=f"{key}.category",
            default=product.category_id if product.category_id in categories_by_id else categories[0].id,
            format_func=lambda value: categories_by_id[value].name) if categories else None
        unit = persistent_selectbox("Unidade", list(dict.fromkeys([product.unit, *UNITS])), key=f"{key}.unit",
                                    default=product.unit)
        sellable = float(product.sale_price or 0) > 0
        sold_as = None
        if sellable:
            sold_as = persistent_selectbox(
                "Como é vendido", ["Pronto para venda", "Preparado na hora"], key=f"{key}.kind",
                default="Preparado na hora" if kinds[product.id] == KIND_PREPARED else "Pronto para venda",
                help="Pronto: sai direto do estoque, sem passar pela cozinha. Preparado: vai para a cozinha e usa a ficha técnica.")
        stations, default_station = station_names(session)
        station_label = None
        if sellable and sold_as == "Preparado na hora" and len(stations) > 1:
            current_station = stations.get(product.station_id, default_station)
            station_label = persistent_selectbox("Estação de preparo", list(stations.values()),
                                                 key=f"{key}.station", default=current_station)
        first, second = st.columns(2)
        with first:
            cost = persistent_number_input("Custo", key=f"{key}.cost", default=float(product.cost_price),
                                           min_value=0.0, step=0.5)
        with second:
            sale = persistent_number_input("Venda", key=f"{key}.sale", default=float(product.sale_price),
                                           min_value=0.0, step=0.5)
        minimum = persistent_number_input("Estoque mínimo", key=f"{key}.minimum",
                                          default=float(stock.minimum_quantity if stock else 0), min_value=0.0, step=1.0)
        active = persistent_checkbox("Produto ativo", key=f"{key}.active", default=product.active)
        if st.button("Salvar alterações", type="primary", key=f"{key}.submit"):
            name_error = _product_name_error(session, name.strip(), product.id)
            if name_error:
                st.error(name_error)
                return
            previous_cost, previous_sale = product.cost_price, product.sale_price
            product.name = name.strip()
            product.category_id = category_id
            product.unit = unit
            product.cost_price = cost
            product.sale_price = sale
            product.active = active
            if sellable and sale > 0:
                product.requires_preparation = sold_as == "Preparado na hora"
            if station_label is not None:
                product.station_id = next((sid for sid, label in stations.items() if label == station_label), None)
            tracks_own_stock = sale <= 0 or sold_as == "Pronto para venda"
            if stock is None and tracks_own_stock:
                stock = Stock(product_id=product.id, quantity=0, minimum_quantity=minimum)
                session.add(stock)
            elif stock is not None:
                stock.minimum_quantity = minimum
            if previous_cost != cost or previous_sale != sale:
                audit(session, "Preço de produto alterado",
                      f"{product.code}: custo {previous_cost:.2f} → {cost:.2f}; venda {previous_sale:.2f} → {sale:.2f}",
                      responsible)
            audit(session, "Produto atualizado", f"{product.code} · {product.name}", responsible)
            session.commit()
            flash("Produto atualizado.", ":material/check_circle:")
            st.rerun()


def _render_addons_tab(session: Session) -> None:
    """Adicionais: extras cobrados à parte (shot extra, leite vegetal). Sem tamanhos, só nome e preço."""
    responsible = st.session_state.get("acting_user", "SISTEMA_HOMOLOGACAO")
    st.caption("Extras cobrados à parte, como shot extra ou leite vegetal. Escolha-se no pedido, item a item. "
               "Se o adicional gasta um insumo, o estoque é baixado junto com o preparo.")
    addons = session.scalars(select(Addon).order_by(Addon.name)).all()
    supplies = session.scalars(select(Product).where(Product.sale_price <= 0, Product.active.is_(True))
                               .order_by(Product.name)).all()
    supplies_by_id = {product.id: product for product in supplies}
    # Insumos já vinculados mas hoje inativos continuam conhecidos: antes a tabela mostrava "—" e salvar
    # qualquer alteração do adicional apagava o vínculo sem aviso.
    missing = {addon.ingredient_id for addon in addons if addon.ingredient_id} - set(supplies_by_id)
    linked_by_id = {**supplies_by_id, **({product.id: product for product in session.scalars(
        select(Product).where(Product.id.in_(missing)))} if missing else {})}
    none_label = "Nenhum (só cobra o preço)"

    if addons:
        st.dataframe([{
            "Adicional": addon.name, "Preço": currency(addon.price),
            "Insumo consumido": (f"{quantity(addon.ingredient_quantity)} {linked_by_id[addon.ingredient_id].unit} de "
                                 f"{linked_by_id[addon.ingredient_id].name}") if addon.ingredient_id in linked_by_id else "—",
            "Situação": "Ativo" if addon.active else "Inativo",
        } for addon in addons], width="stretch", hide_index=True)
    else:
        st.info("Nenhum adicional cadastrado ainda.")

    st.subheader("Novo adicional")
    with st.form("inventory.addon.form", clear_on_submit=True):
        name = st.text_input("Nome", placeholder="Ex.: Shot extra")
        price = st.number_input("Preço (R$)", min_value=0.0, step=0.5, format="%.2f")
        supply_column, amount_column = st.columns([3, 2])
        supply_label = supply_column.selectbox("Insumo consumido (opcional)", [none_label, *[
            f"{product.name} ({product.unit})" for product in supplies]])
        amount = amount_column.number_input("Quantidade por unidade", min_value=0.0, step=0.001, format="%.3f")
        submitted = st.form_submit_button("Cadastrar adicional", type="primary")
    if submitted:
        clean = name.strip()
        supply = next((product for product in supplies if f"{product.name} ({product.unit})" == supply_label), None)
        if not clean:
            st.error("Informe o nome.")
        elif session.scalar(select(Addon.id).where(func.lower(Addon.name) == clean.lower())):
            st.error("Já existe um adicional com esse nome.")
        elif supply is not None and amount <= 0:
            st.error("Informe a quantidade de insumo consumida por unidade.")
        else:
            session.add(Addon(name=clean, price=price, ingredient_id=supply.id if supply else None,
                              ingredient_quantity=amount if supply else 0))
            audit(session, "Adicional cadastrado", f"{clean} · {currency(price)}", responsible)
            session.commit()
            flash(f"Adicional {clean} cadastrado.", "➕")
            st.rerun()

    if addons:
        with st.expander("Editar adicional"):
            by_id = {addon.id: addon for addon in addons}
            selected_id = st.selectbox("Adicional", list(by_id), format_func=lambda value: by_id[value].name,
                                       key="inventory.addon.edit")
            addon = by_id[selected_id]
            key = f"inventory.addon.edit.{addon.id}"
            new_price = st.number_input("Preço (R$)", min_value=0.0, step=0.5, format="%.2f",
                                        value=float(addon.price), key=f"{key}.price")
            choices = list(supplies)
            current_supply = linked_by_id.get(addon.ingredient_id)
            if current_supply is not None and current_supply.id not in supplies_by_id:
                choices.append(current_supply)  # mantém o vínculo atual mesmo com o insumo inativo
            options = [none_label, *[f"{product.name} ({product.unit})" for product in choices]]
            current = f"{current_supply.name} ({current_supply.unit})" if current_supply else none_label
            new_supply = st.selectbox("Insumo consumido", options, index=options.index(current), key=f"{key}.supply")
            new_amount = st.number_input("Quantidade por unidade", min_value=0.0, step=0.001, format="%.3f",
                                         value=float(addon.ingredient_quantity), key=f"{key}.amount")
            active = st.checkbox("Ativo (aparece no pedido)", value=addon.active, key=f"{key}.active")
            if st.button("Salvar adicional", type="primary", key=f"{key}.save"):
                supply = next((product for product in choices if f"{product.name} ({product.unit})" == new_supply), None)
                if supply is not None and new_amount <= 0:
                    st.error("Informe a quantidade de insumo consumida por unidade.")
                else:
                    previous = float(addon.price)
                    addon.price, addon.active = new_price, active
                    addon.ingredient_id = supply.id if supply else None
                    addon.ingredient_quantity = new_amount if supply else 0
                    if previous != new_price:
                        audit(session, "Preço de adicional alterado",
                              f"{addon.name}: {previous:.2f} → {new_price:.2f}", responsible)
                    session.commit()
                    flash("Adicional atualizado. Pedidos já feitos mantêm o preço da época.", ":material/check_circle:")
                    st.rerun()


def _render_purchases_tab(session: Session) -> None:
    responsible = st.session_state.get("acting_user", "SISTEMA_HOMOLOGACAO")
    candidates = session.scalars(select(Product).where(Product.active.is_(True)).order_by(Product.name)).all()
    kinds = classify_products(session, candidates)
    stocked = [product for product in candidates if kinds[product.id] != KIND_PREPARED]
    if not stocked:
        st.info("Cadastre insumos ou produtos prontos em Produtos para registrar compras.")
        return
    by_id = {product.id: product for product in stocked}
    balances = dict(session.execute(select(Stock.product_id, Stock.quantity)).all())
    st.caption("Registre a nota de compra: o estoque aumenta e o **custo médio** do item é recalculado, "
               "o que deixa o CMV e as margens mais fiéis ao que você realmente paga.")
    nonce = st.session_state.get("inventory.purchase.nonce", 0)
    product_id = st.selectbox("O que você comprou?", list(by_id), key=f"inventory.purchase.product.{nonce}",
                              format_func=lambda value: f"{by_id[value].name} · {by_id[value].unit}")
    product = by_id[product_id]
    on_hand = float(balances.get(product.id, 0) or 0)
    columns = st.columns(2)
    bought = columns[0].number_input(f"Quantidade comprada ({product.unit})", min_value=0.0, value=0.0, step=1.0,
                                     key=f"inventory.purchase.qty.{nonce}.{product.id}")
    unit_cost = columns[1].number_input(f"Custo por {product.unit} (R$)", min_value=0.0,
                                        value=float(product.cost_price or 0), step=0.5, format="%.2f",
                                        key=f"inventory.purchase.cost.{nonce}.{product.id}")
    st.caption(f"Em estoque: {quantity(on_hand)} {product.unit} · custo médio atual: {currency(product.cost_price)}")
    if bought > 0 and unit_cost > 0:
        projected = weighted_average_cost(on_hand, product.cost_price, bought, unit_cost)
        total = bought * unit_cost
        arrow = "→" if abs(projected - product.cost_price) >= 0.005 else "="
        st.info(f"Total da compra {currency(total)} · custo médio {currency(product.cost_price)} {arrow} "
                f"**{currency(projected)}** · novo saldo {quantity(on_hand + bought)} {product.unit}")
    supplier = st.text_input("Fornecedor (opcional)", key=f"inventory.purchase.supplier.{nonce}", max_chars=120)
    schedule = st.toggle("Lançar em Contas a pagar", key=f"inventory.purchase.schedule.{nonce}",
                         help="Cria a conta no Financeiro com o valor total da compra.")
    due_date = None
    if schedule:
        due_date = st.date_input("Vencimento", value=local_today(), key=f"inventory.purchase.due.{nonce}", format="DD/MM/YYYY")
    if st.button("Registrar compra", type="primary", key="inventory.purchase.submit"):
        try:
            result = register_purchase(session, product.id, bought, unit_cost, supplier, due_date, responsible)
            st.session_state["inventory.purchase.nonce"] = nonce + 1
            flash(f"Compra de {currency(result['total'])} registrada. Custo médio de {product.name}: "
                  f"{currency(result['previous_cost'])} → {currency(result['new_cost'])}.", ":material/receipt_long:")
            st.rerun()
        except ValueError as error:
            st.error(str(error))

    history = session.execute(
        select(Purchase, Product.name, Product.unit).join(Product, Product.id == Purchase.product_id)
        .order_by(Purchase.created_at.desc(), Purchase.id.desc()).limit(30)
    ).all()
    with st.expander(f"Últimas compras ({len(history)})", expanded=False):
        if not history:
            st.caption("Nenhuma compra registrada ainda.")
        else:
            st.dataframe([{
                "Data": date_time(row.created_at), "Produto": name,
                "Quantidade": f"{quantity(row.quantity)} {unit}", "Custo unit.": currency(row.unit_cost),
                "Total": currency(row.total), "Custo médio": f"{currency(row.previous_cost)} → {currency(row.new_cost)}",
                "Fornecedor": row.supplier or "—",
            } for row, name, unit in history], width="stretch", hide_index=True)


def _render_products_tab(session: Session) -> None:
    responsible = st.session_state.get("acting_user", "SISTEMA_HOMOLOGACAO")
    categories = session.scalars(select(Category).order_by(Category.name)).all()
    _render_category_form(session, responsible)
    _render_product_registration(session, categories, responsible)
    _render_product_edit(session, categories, responsible)


def render(session: Session) -> None:
    section_heading("Estoque", "Visibilidade de saldo, custo e risco operacional")
    rows = session.execute(select(Product, Stock).join(Stock, Stock.product_id == Product.id).order_by(Product.name)).all()
    active_count = session.scalar(select(func.count(Product.id)).where(Product.active.is_(True))) or 0
    levels = {product.id: stock_level(stock.quantity, stock.minimum_quantity) for product, stock in rows}
    critical_count = sum(level in ("Zerado", "Crítico") for level in levels.values())
    attention_count = sum(level == "Atenção" for level in levels.values())
    inventory_value = sum(stock.quantity * product.cost_price for product, stock in rows)
    kpis = st.columns(4)
    with kpis[0]: metric_card("Produtos ativos", str(active_count), "No catálogo", prominent=True)
    with kpis[1]: metric_card("Em atenção", str(attention_count), "Acima de 20% e abaixo de 50% do mínimo", prominent=True)
    with kpis[2]: metric_card("Críticos", str(critical_count), "Até 20% do mínimo ou zerados", prominent=True)
    with kpis[3]: metric_card("Valor em estoque", currency(inventory_value), "Custo cadastrado × saldo", prominent=True)
    recommendations = purchase_recommendations(session)
    urgent_actions = [item for item in recommendations if item["needs_action"]]
    st.subheader("Ações recomendadas")
    if urgent_actions:
        action_columns = st.columns(2)
        for index, item in enumerate(urgent_actions[:4]):
            product = item["product"]
            days_left = item["days_remaining"]
            urgency = "🚨" if item["stock"].quantity <= 0 or (days_left is not None and days_left <= 3) else "⚠"
            days_text = f"Restam aproximadamente {days_left:.0f} dias de estoque." if days_left is not None else "Sem consumo recente suficiente para estimar cobertura."
            with action_columns[index % 2]:
                with st.container(border=True):
                    st.markdown(f"**{urgency} Comprar {product.name}**")
                    st.caption(days_text)
                    st.write(f"Sugestão: {quantity(item['suggested_quantity'])} {product.unit}")
                    st.caption(item["reason"])
    else:
        adequate = next((item for item in recommendations if item["days_remaining"] is not None
                         and item["days_remaining"] > 20), None)
        if adequate:
            st.success(f"{adequate['product'].name} em nível adequado · previsão superior a 20 dias.")
        else:
            st.info("Sem itens críticos. Registre movimentações para melhorar previsões de compra.")
    st.write("")
    tabs = st.tabs(["Posição", "Movimentar", "Compras", "Produtos", "Ficha técnica", "Adicionais", "Sugestão de compra"])
    with tabs[0]:
        if rows:
            data = []
            kinds = classify_products(session, [product for product, _ in rows])
            for product, stock in rows:
                data.append({"Código": product.code, "Produto": product.name, "Tipo": kinds[product.id],
                             "Estoque": f"{quantity(stock.quantity)} {product.unit}",
                             "Mínimo": f"{quantity(stock.minimum_quantity)} {product.unit}",
                             "Custo": currency(product.cost_price), "Nível": levels[product.id]})
            query = persistent_text_input("Pesquisar estoque", key="inventory.search", placeholder="Produto ou código")
            table = pd.DataFrame(data)
            if query:
                match = table["Código"].str.contains(query, case=False, na=False) | table["Produto"].str.contains(query, case=False, na=False)
                table = table[match]
            dark = is_dark()
            ink, stripes = ("#F4E9D8", ("#2A2019", "#241B15")) if dark else ("#30251D", ("#FFFFFF", "#FCFAF7"))
            low, attention_tone, healthy = (
                ("#4A2620; color: #FFB4A6", "#4A3A17; color: #F2CB77", "#1F3A29; color: #9AD8B0") if dark
                else ("#FCE8E5; color: #8E332A", "#FFF3D7; color: #7C5200", "#E8F3EA; color: #315D3B"))
            def row_style(row):
                return [f"background-color: {stripes[row.name % 2]}; color: {ink}" for _ in row]
            def status_style(value):
                if value in ("Crítico", "Zerado"):
                    return f"background-color: {low}; font-weight: 700"
                if value == "Atenção":
                    return f"background-color: {attention_tone}; font-weight: 700"
                return f"background-color: {healthy}; font-weight: 700"
            styled_table: Styler = table.style.apply(row_style, axis=1).map(status_style, subset=["Nível"])
            st.dataframe(styled_table, width="stretch", height=440, hide_index=True)
            zero_count = sum(level == "Zerado" for level in levels.values())
            only_critical = sum(level == "Crítico" for level in levels.values())
            if zero_count:
                st.error(f"{zero_count} item(ns) sem saldo. Confira antes de aceitar novos pedidos.")
            elif only_critical:
                st.warning(f"{only_critical} item(ns) abaixo de 20% do estoque mínimo.")
        else:
            st.info("Cadastre produtos e insumos para iniciar o controle de estoque.")
        # Join em vez de session.get por linha (até 30 consultas extras ao Supabase).
        movements = session.execute(
            select(StockMovement, Product.name).join(Product, Product.id == StockMovement.product_id)
            .order_by(StockMovement.created_at.desc(), StockMovement.id.desc()).limit(30)).all()
        if movements:
            with st.expander("Histórico recente de movimentações"):
                st.dataframe([{"Data e hora": date_time(movement.created_at), "Produto": name,
                               "Tipo": movement.movement_type, "Quantidade": quantity(movement.quantity), "Motivo": movement.reason}
                              for movement, name in movements], width="stretch", hide_index=True)
    with tabs[1]:
        products = session.scalars(select(Product).order_by(Product.name)).all()
        if products:
            products_by_id = {product.id: product for product in products}
            product_id = persistent_selectbox("Produto / insumo", list(products_by_id), key="inventory.movement.product",
                                              default=products[0].id,
                                              format_func=lambda value: f"{products_by_id[value].name} · {products_by_id[value].unit}")
            product = products_by_id[product_id]
            movement_type = persistent_selectbox("Movimentação", ["Entrada", "Saída", "Ajuste", "Perda"],
                                                 key="inventory.movement.type", default="Entrada")
            # Mínimo 0: "Ajuste" grava o saldo contado, que pode ser zero; nos demais tipos o serviço exige > 0.
            amount = persistent_number_input("Quantidade", key="inventory.movement.quantity", default=0.01,
                                             min_value=0.0, step=1.0,
                                             help="No Ajuste, informe o saldo contado (pode ser 0).")
            reason = persistent_text_input("Motivo", key="inventory.movement.reason")
            if st.button("Registrar movimentação", type="primary", key="inventory.movement.submit"):
                try:
                    move_stock(session, product.id, movement_type, amount, reason,
                               st.session_state.get("acting_user", "SISTEMA_HOMOLOGACAO"))
                    flash("Movimentação registrada e auditada.", ":material/inventory_2:")
                    st.rerun()
                except ValueError as error:
                    st.error(str(error))
    with tabs[2]:
        _render_purchases_tab(session)
    with tabs[3]:
        _render_products_tab(session)
    with tabs[4]:
        _render_recipe_tab()
    with tabs[5]:
        _render_addons_tab(session)
    with tabs[6]:
        st.caption("Cálculo com saídas/perdas dos últimos 7 dias, comparadas aos 7 dias anteriores. Meta de cobertura: 14 dias.")
        suggestions = [item for item in recommendations if item["needs_action"]]
        if suggestions:
            columns = st.columns(2)
            for index, item in enumerate(suggestions):
                product = item["product"]
                days_text = f"{item['days_remaining']:.0f} dias restantes" if item["days_remaining"] is not None else "Cobertura não estimada"
                with columns[index % 2]:
                    with st.container(border=True):
                        st.markdown(f"### {product.name}")
                        st.caption(f"Saldo: {quantity(item['stock'].quantity)} {product.unit} · {days_text}")
                        st.write(f"Consumo médio: {item['daily_average']:.2f} {product.unit}/dia")
                        st.markdown(f"**Sugestão: comprar {quantity(item['suggested_quantity'])} {product.unit}**")
                        st.caption(item["reason"])
        else:
            st.success("Sem sugestão de compra imediata. Estoque acima da cobertura recomendada.")
