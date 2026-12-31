import html
import json
import os
import re
import sqlite3
import urllib.request
from urllib.parse import quote
from datetime import date, datetime, timedelta
import pandas as pd
import plotly.graph_objects as go
from plotly.offline import get_plotlyjs
import streamlit as st
import streamlit.components.v1 as components
from streamlit_autorefresh import st_autorefresh
import yfinance as yf
import streamlit_authenticator as stauth

# ---------------------------------------------------------
# 모바일 전용 페이지 설정 (상단 1회만 호출)
# ---------------------------------------------------------
st.set_page_config(
    page_title="재정 관리 앱 (모바일)",
    layout="wide",
    initial_sidebar_state="collapsed"
)

_treemap_source_dir = os.path.dirname(os.path.abspath(__file__))
_treemap_component_path = os.path.join(
    _treemap_source_dir, "treemap_component"
)
if not os.path.isfile(os.path.join(_treemap_component_path, "index.html")):
    _treemap_component_path = os.path.abspath(
        os.path.join(_treemap_source_dir, "..", "..", "treemap_component")
    )
if not os.path.isfile(os.path.join(_treemap_component_path, "index.html")):
    st.error(
        "트리맵 컴포넌트 파일이 없습니다. "
        "앱 스크립트와 함께 treemap_component/index.html도 배포해 주세요."
    )
    st.stop()

TREEMAP_COMPONENT = components.declare_component(
    "portfolio_clickable_treemap",
    path=_treemap_component_path,
)

# ---------------------------------------------------------
# DB 및 백업 설정
# ---------------------------------------------------------
DB_FILE = "stock_data.db"
BACKUP_FILE = "portfolio_backup.json"
TREEMAP_PRESET_DIR = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), ".data", "treemap_presets"
)
TREEMAP_CAT_OPTIONS = {
    "소유자(WHOSE)": "whose",
    "구분": "account_type",
    "금융사": "broker",
    "보유항목(ITEM)": "item_name",
    "계좌번호": "account_num",
    "분류1": "category1",
    "분류2": "category2",
    "분류3": "category3",
    "분류4": "category4",
}
TREEMAP_COLOR_OPTIONS = [
    "총 누적 수익률 (%)",
    "1) 일간 : 장중·프리마켓은 직전 정규장 종가 대비 / 애프터마켓은 당일 정규장 종가 대비",
    "2) 주간 : 전주 종가 대비 현재 최신 가격 등락률",
    "3) 월간 : 전월 종가 대비 현재 최신 가격 등락률",
    "4) 연간 : 전년 종가 대비 현재 최신 가격 등락률",
    "5) 특정 지정 날짜 이후 : 해당일 종가 대비 현재 최신 가격 등락률",
]


def get_connection():
    return sqlite3.connect(DB_FILE, timeout=10.0)


def hash_pw(password_str: str) -> str:
    """streamlit_authenticator 최신/구버전 호환 비밀번호 해시 생성"""
    try:
        # 최신 버전 (v0.3.0 이상)
        return stauth.Hasher.hash(password_str)
    except AttributeError:
        # 구버전
        return stauth.Hasher([password_str]).generate()[0]


def init_db():
    """DB 초기화, portfolio 및 users 테이블 생성 및 초기 데이터 구성"""
    conn = get_connection()
    count = 0
    try:
        cursor = conn.cursor()
        cursor.execute("BEGIN IMMEDIATE")
        # 포트폴리오 테이블 생성
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS portfolio (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                record_date TEXT,
                whose TEXT DEFAULT '본인',
                broker TEXT,
                account_num TEXT,
                account_type TEXT,
                item_name TEXT,
                ticker TEXT,
                category1 TEXT,
                category2 TEXT,
                category3 TEXT,
                category4 TEXT,
                buy_price REAL,
                quantity REAL,
                current_price REAL,
                currency TEXT DEFAULT 'KRW',
                exchange_rate REAL DEFAULT 1.0
            )
        """)
        
        cursor.execute("PRAGMA table_info(portfolio)")
        columns = [column[1] for column in cursor.fetchall()]
        if "whose" not in columns:
            cursor.execute("ALTER TABLE portfolio ADD COLUMN whose TEXT DEFAULT '본인'")

        # 사용자 계정 관리 테이블 생성
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS users (
                username TEXT PRIMARY KEY,
                email TEXT,
                name TEXT,
                password_hash TEXT,
                is_admin INTEGER DEFAULT 0
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS treemap_user_preferences (
                username TEXT PRIMARY KEY,
                conditions_json TEXT NOT NULL,
                updated_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
            )
        """)

        # 최초 실행 시 기본 계정 생성 (admin / 1234, user1 / 1234, user2 / 1234)
        cursor.execute("SELECT COUNT(*) FROM users")
        if cursor.fetchone()[0] == 0:
            pw_1234 = hash_pw("1234")
            default_users = [
                ("admin", "admin@example.com", "관리자", pw_1234, 1),
                ("user1", "user1@example.com", "본인", pw_1234, 0),
                ("user2", "user2@example.com", "김병주", pw_1234, 0)
            ]
            cursor.executemany("""
                INSERT INTO users (username, email, name, password_hash, is_admin)
                VALUES (?, ?, ?, ?, ?)
            """, default_users)

        conn.commit()

        cursor.execute("SELECT COUNT(*) FROM portfolio")
        count = cursor.fetchone()[0]
    finally:
        conn.close()

    if count == 0 and os.path.exists(BACKUP_FILE):
        try:
            with open(BACKUP_FILE, "r", encoding="utf-8") as f:
                content = f.read()
            import_backup_json(content, replace=False)
        except Exception:
            pass


def load_users_config():
    """DB에서 사용자 정보를 읽어와 authenticator 설정 생성"""
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT username, email, name, password_hash, is_admin FROM users")
        rows = cursor.fetchall()
        usernames_dict = {}
        admin_usernames = set()
        for row in rows:
            u_id, email, name, pw_hash, is_admin = row
            usernames_dict[u_id] = {
                'email': email,
                'name': name,
                'password': pw_hash
            }
            if is_admin == 1:
                admin_usernames.add(u_id)
        return {'credentials': {'usernames': usernames_dict}}, admin_usernames
    finally:
        conn.close()


# DB 초기화 및 계정 정보 로드
init_db()
config, admin_usernames = load_users_config()

# 인증 객체 생성
authenticator = stauth.Authenticate(
    config['credentials'],
    'portfolio_login_cookie',
    'portfolio_secret_key',
    30
)

# 로그인 위젯 렌더링
authenticator.login()

# 로그인 상태 검증
if st.session_state.get("authentication_status") is False:
    st.error("아이디 또는 비밀번호가 올바르지 않습니다.")
    st.stop()  # 코드 실행 중단 (메인 화면 숨김)
elif st.session_state.get("authentication_status") is None:
    st.warning("아이디와 비밀번호를 입력해 주세요. (예: ID: admin / PW: 1234)")
    st.stop()  # 코드 실행 중단 (메인 화면 숨김)

# --- 로그인 성공 시 아래 코드 정상 실행 ---
st.sidebar.markdown(f"👋 환영합니다, **{st.session_state['name']}** 님!")
authenticator.logout('로그아웃', 'sidebar')
st.sidebar.markdown("---")

logged_in_username = st.session_state.get("username")
logged_in_user = st.session_state.get("name")
is_current_user_admin = (logged_in_username in admin_usernames) or (logged_in_user == "관리자")


def export_backup_json():
    """DB 내의 데이터, 사용자(계정) 정보 및 분석 조건(Treemap 프리셋)을 하나의 JSON 백업 파일로 저장"""
    conn = get_connection()
    try:
        # 포트폴리오 데이터 읽기
        df_portfolio = pd.read_sql("""
            SELECT record_date, whose, broker, account_num, account_type, item_name, ticker,
                   category1, category2, category3, category4, buy_price, quantity,
                   current_price, currency, exchange_rate
            FROM portfolio
        """, conn)
        portfolio_records = df_portfolio.to_dict(orient="records")
        
        # 사용자(계정) 정보 읽기
        df_users = pd.read_sql("""
            SELECT username, email, name, password_hash, is_admin
            FROM users
        """, conn)
        users_records = df_users.to_dict(orient="records")
        
        # 분석 조건(프리셋) 정보 함께 읽기
        presets_data = {}
        _ensure_treemap_preset_dir()
        if os.path.exists(TREEMAP_PRESET_DIR):
            for fname in os.listdir(TREEMAP_PRESET_DIR):
                if fname.endswith(".json"):
                    preset_name = fname[:-5]
                    fpath = os.path.join(TREEMAP_PRESET_DIR, fname)
                    try:
                        with open(fpath, "r", encoding="utf-8") as pf:
                            presets_data[preset_name] = json.load(pf)
                    except Exception:
                        pass

        # 통합 백업 페이로드 생성
        backup_payload = {
            "portfolio": portfolio_records,
            "users": users_records,
            "treemap_presets": presets_data
        }
        
        json_bytes = json.dumps(backup_payload, ensure_ascii=False, indent=2)
        with open(BACKUP_FILE, "w", encoding="utf-8") as f:
            f.write(json_bytes)
        return json_bytes
    except Exception:
        return None
    finally:
        conn.close()


def import_backup_json(json_content, replace=True):
    """JSON 백업 데이터를 DB(포트폴리오, 사용자) 및 분석 조건(Treemap 프리셋) 파일로 복원"""
    conn = get_connection()
    try:
        if isinstance(json_content, bytes):
            json_content = json_content.decode("utf-8")
        data = json.loads(json_content)
        if not data:
            return 0
        
        # 하위 호환성 처리 (기존의 리스트 형태 백업 파일인 경우)
        if isinstance(data, list):
            portfolio_data = data
            users_data = []
            presets_data = {}
        elif isinstance(data, dict):
            portfolio_data = data.get("portfolio", [])
            users_data = data.get("users", [])
            presets_data = data.get("treemap_presets", {})
        else:
            return 0

        # 포트폴리오 데이터 처리
        df_portfolio = pd.DataFrame(portfolio_data)
        required_cols = [
            "record_date", "whose", "broker", "account_num", "account_type", "item_name",
            "ticker", "category1", "category2", "category3", "category4",
            "buy_price", "quantity", "current_price", "currency", "exchange_rate"
        ]
        for col in required_cols:
            if col not in df_portfolio.columns:
                df_portfolio[col] = None
        df_portfolio["currency"] = df_portfolio["currency"].fillna("KRW")
        df_portfolio["exchange_rate"] = pd.to_numeric(df_portfolio["exchange_rate"], errors="coerce").fillna(1.0)
        df_portfolio["whose"] = df_portfolio["whose"].fillna("본인")
        df_portfolio["buy_price"] = pd.to_numeric(df_portfolio["buy_price"], errors="coerce").fillna(0.0)
        df_portfolio["quantity"] = pd.to_numeric(df_portfolio["quantity"], errors="coerce").fillna(0.0)
        df_portfolio["current_price"] = pd.to_numeric(df_portfolio["current_price"], errors="coerce").fillna(0.0)
        
        cursor = conn.cursor()
        if replace:
            cursor.execute("DELETE FROM portfolio")
        
        df_portfolio[required_cols].to_sql("portfolio", conn, if_exists="append", index=False)

        # 사용자 정보 복원 처리
        if users_data:
            df_users = pd.DataFrame(users_data)
            user_cols = ["username", "email", "name", "password_hash", "is_admin"]
            for col in user_cols:
                if col not in df_users.columns:
                    df_users[col] = None
            df_users["is_admin"] = pd.to_numeric(df_users["is_admin"], errors="coerce").fillna(0).astype(int)
            
            if replace:
                cursor.execute("DELETE FROM users")
            
            # 기존 사용자 데이터와 중복(PRIMARY KEY 충돌) 시 무시 또는 덮어쓰기 위해 INSERT OR REPLACE 사용
            for _, u_row in df_users[user_cols].dropna(subset=["username"]).iterrows():
                cursor.execute("""
                    INSERT OR REPLACE INTO users (username, email, name, password_hash, is_admin)
                    VALUES (?, ?, ?, ?, ?)
                """, (u_row["username"], u_row["email"], u_row["name"], u_row["password_hash"], u_row["is_admin"]))

        conn.commit()

        # 분석 조건(프리셋) 복원
        if presets_data:
            _ensure_treemap_preset_dir()
            for p_name, p_payload in presets_data.items():
                save_treemap_preset(p_name, p_payload)
        
        export_backup_json()
        return len(df_portfolio)
    except Exception as e:
        conn.rollback()
        print(f"Restore error: {e}")
        return 0
    finally:
        conn.close()


# ---------------------------------------------------------
# Treemap 분석 조건 저장/불러오기
# ---------------------------------------------------------
def _ensure_treemap_preset_dir():
    os.makedirs(TREEMAP_PRESET_DIR, exist_ok=True)


def _safe_preset_filename(name):
    cleaned = "".join(
        ch for ch in str(name).strip() if ch.isalnum() or ch in " _-().[]"
    ).strip()
    return cleaned[:80]


def list_treemap_presets():
    _ensure_treemap_preset_dir()
    names = []
    for fname in sorted(os.listdir(TREEMAP_PRESET_DIR)):
        if fname.endswith(".json"):
            names.append(fname[:-5])
    return names


def save_treemap_preset(name, payload):
    safe = _safe_preset_filename(name)
    if not safe:
        return None
    _ensure_treemap_preset_dir()
    path = os.path.join(TREEMAP_PRESET_DIR, f"{safe}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    return safe


def load_treemap_preset(name):
    safe = _safe_preset_filename(name)
    path = os.path.join(TREEMAP_PRESET_DIR, f"{safe}.json")
    if not os.path.exists(path):
        return None
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def delete_treemap_preset(name):
    safe = _safe_preset_filename(name)
    path = os.path.join(TREEMAP_PRESET_DIR, f"{safe}.json")
    if os.path.exists(path):
        os.remove(path)
        return True
    return False


def _to_date_str(val):
    if val is None or val == "":
        return None
    if isinstance(val, datetime):
        return val.strftime("%Y-%m-%d")
    if isinstance(val, date):
        return val.strftime("%Y-%m-%d")
    return str(val)[:10]


def _parse_iso_date(val):
    text = _to_date_str(val)
    if not text:
        return None
    try:
        return datetime.strptime(text, "%Y-%m-%d").date()
    except Exception:
        return None


def apply_treemap_preset(payload, available_whose_list, whose_date_map):
    """
    저장된 조건 불러오기 시:
    - 소유자(WHOSE) 선택 및 소유자별 입력 날짜는 연동하지 않고 사용자가 현재 화면에서 선택한 값 유지.
    - 포트폴리오 TREEMAP 분석 옵션(계층 L1~L4, 색상 옵션, 커스텀 기준일자, 과거 시세 옵션, 드릴다운)만 반영.
    """
    cat_keys = list(TREEMAP_CAT_OPTIONS.keys())
    l234 = ["없음"] + cat_keys

    # --- 과거 시세 및 TREEMAP 분석 연동 옵션 적용 ---
    st.session_state["treemap_use_hist"] = bool(payload.get("use_historical_price", False))
    hist_date = _parse_iso_date(payload.get("target_eval_date"))
    if hist_date:
        st.session_state["treemap_hist_date"] = hist_date

    l1 = payload.get("l1")
    l2 = payload.get("l2")
    l3 = payload.get("l3")
    l4 = payload.get("l4")
    if l1 in cat_keys:
        st.session_state["treemap_l1"] = l1
    if l2 in l234:
        st.session_state["treemap_l2"] = l2
    if l3 in l234:
        st.session_state["treemap_l3"] = l3
    if l4 in l234:
        st.session_state["treemap_l4"] = l4

    color_option = payload.get("color_option")
    if color_option in TREEMAP_COLOR_OPTIONS:
        st.session_state["treemap_color_option"] = color_option
    custom_base = _parse_iso_date(payload.get("custom_base_date"))
    if custom_base:
        st.session_state["treemap_custom_base_date"] = custom_base

    drill = payload.get("drilldown")
    if drill:
        st.session_state["treemap_drilldown_selector"] = drill


def collect_treemap_preset_payload(
    selected_whose_list,
    owner_selected_dates,
    use_historical_price,
    target_eval_date,
    l1,
    l2,
    l3,
    l4,
    color_option,
    custom_base_date,
    drilldown,
):
    return {
        "saved_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "whose": list(selected_whose_list),
        "owner_dates": {w: owner_selected_dates.get(w) for w in selected_whose_list},
        "use_historical_price": bool(use_historical_price),
        "target_eval_date": _to_date_str(target_eval_date) if use_historical_price else None,
        "l1": l1,
        "l2": l2,
        "l3": l3,
        "l4": l4,
        "color_option": color_option,
        "custom_base_date": _to_date_str(custom_base_date),
        "drilldown": drilldown,
    }


def render_expandable_tree_table(rows, profit_col_label, rate_col_label):
    """상위 행 더블클릭(또는 ▶ 클릭) 시 하위 행을 펼치는 계층 표."""
    header_html = "".join(
        f"<th>{html.escape(col)}</th>"
        for col in ["구분 항목", "평가액(원)", profit_col_label, rate_col_label, "점유율(%)"]
    )
    body_parts = []
    for row in rows:
        depth = int(row["depth"])
        has_children = bool(row["has_children"])
        hidden_class = " tree-hidden" if depth >= 1 else ""
        parent_cls = " tree-parent" if has_children else ""
        depth_cls = f" depth-{min(depth, 4)}"
        caret = "▶" if has_children else ""
        indent_px = 8 + max(depth, 0) * 18
        label = html.escape(str(row["label"]))
        eval_txt = html.escape(f"₩{row['eval']:,.0f}")
        profit_txt = html.escape(f"₩{row['profit']:,.0f}")
        rate_txt = html.escape(f"{row['rate']:+.2f}%")
        share_txt = html.escape(f"{row['share']:.2f}%")
        parent_id = "" if row["parent_id"] is None else str(row["parent_id"])
        title = "더블클릭하면 하위 항목이 펼쳐집니다." if has_children else ""
        body_parts.append(
            f'<tr class="{parent_cls}{hidden_class}{depth_cls}" data-id="{row["id"]}" '
            f'data-depth="{depth}" '
            f'data-parent="{parent_id}" data-has-children="{str(has_children).lower()}" '
            f'title="{html.escape(title)}">'
            f'<td class="label-cell" style="padding-left:{indent_px}px;">'
            f'<span class="caret" data-id="{row["id"]}">{caret}</span> {label}</td>'
            f'<td class="num">{eval_txt}</td>'
            f'<td class="num">{profit_txt}</td>'
            f'<td class="num">{rate_txt}</td>'
            f'<td class="num">{share_txt}</td>'
            f"</tr>"
        )

    visible_count = sum(1 for r in rows if int(r["depth"]) < 1)
    height = min(760, 90 + 36 * max(visible_count + 2, 6))

    html_doc = f"""
<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8"/>
<style>
  body {{ margin: 0; font-family: "Malgun Gothic", "Segoe UI", sans-serif; color: #17212b; }}
  .hint {{ font-size: 13px; line-height: 1.5; color: #475569; margin: 0 0 10px 0; }}
  .table-wrap {{ width: 100%; overflow-x: auto; border: 1px solid #d7dee8; border-radius: 8px; }}
  table.tree-table {{ width: 100%; min-width: 680px; border-collapse: separate; border-spacing: 0; font-size: 14px; }}
  table.tree-table th {{
    position: sticky; top: 0; z-index: 1; background: #e8eef6;
    color: #243247; text-align: right; padding: 11px 12px;
    border-bottom: 2px solid #c5d0de; white-space: nowrap;
    font-size: 13px; font-weight: 700;
  }}
  table.tree-table th:first-child {{ text-align: left; }}
  table.tree-table td {{
    padding: 10px 12px; border-bottom: 1px solid #e3e8ef;
    white-space: nowrap; line-height: 1.45;
  }}
  table.tree-table td.label-cell {{ max-width: 300px; overflow: hidden; text-overflow: ellipsis; }}
  table.tree-table td.num {{ text-align: right; font-variant-numeric: tabular-nums; font-weight: 600; }}
  table.tree-table tr:nth-child(even) {{ background: #f8fafc; }}
  table.tree-table tr.depth-0 {{ background: #edf3fa; font-weight: 700; }}
  table.tree-table tr.depth-1 {{ color: #26384d; }}
  table.tree-table tr.tree-parent {{ cursor: pointer; }}
  table.tree-table tr.tree-parent:hover {{ background: #e2edff; }}
  table.tree-table tr.tree-hidden {{ display: none; }}
  .caret {{
    display: inline-block; width: 18px; color: #174ea6; font-size: 14px;
    font-weight: 700;
    user-select: none;
  }}
  @media (max-width: 700px) {{
    table.tree-table {{ font-size: 13px; }}
    table.tree-table th {{ padding: 9px 10px; font-size: 14px; }}
    table.tree-table td {{ padding: 9px 10px; }}
  }}
</style>
</head>
<body>
  <p class="hint">상위 항목을 더블클릭하거나 ▶ 를 누르면 하위 세부 항목이 펼쳐집니다.</p>
  <div class="table-wrap">
    <table class="tree-table">
      <thead><tr>{header_html}</tr></thead>
      <tbody>
        {''.join(body_parts)}
      </tbody>
    </table>
  </div>
  <script>
    function childrenOf(id) {{
      return Array.from(document.querySelectorAll('tr[data-parent="' + id + '"]'));
    }}
    function hideDescendants(id) {{
      childrenOf(id).forEach(function(child) {{
        child.classList.add('tree-hidden');
        var caret = child.querySelector('.caret');
        if (caret && child.dataset.hasChildren === 'true') caret.textContent = '▶';
        hideDescendants(child.dataset.id);
      }});
    }}
    function toggleRow(id) {{
      var kids = childrenOf(id);
      if (!kids.length) return;
      var expand = kids[0].classList.contains('tree-hidden');
      var row = document.querySelector('tr[data-id="' + id + '"]');
      var caret = row ? row.querySelector('.caret') : null;
      if (expand) {{
        kids.forEach(function(child) {{ child.classList.remove('tree-hidden'); }});
        if (caret) caret.textContent = '▼';
      }} else {{
        hideDescendants(id);
        if (caret) caret.textContent = '▶';
      }}
    }}
    document.querySelectorAll('tr.tree-parent').forEach(function(row) {{
      row.addEventListener('dblclick', function() {{ toggleRow(row.dataset.id); }});
    }});
    document.querySelectorAll('.caret').forEach(function(el) {{
      if (!el.textContent) return;
      el.addEventListener('click', function(ev) {{
        ev.stopPropagation();
        toggleRow(el.dataset.id);
      }});
    }});
  </script>
</body>
</html>
"""
    components.html(html_doc, height=height, scrolling=True)


def render_clickable_treemap(fig, chart_nodes, height=700):
    fig.update_layout(autosize=True, height=height)
    ticker_urls = {}
    for node_id, node in chart_nodes.items():
        ticker = node.get("ticker")
        currency = node.get("currency")
        if not ticker or not currency:
            continue

        if currency == "KRW":
            if not re.fullmatch(r"\d{6}\.(?:KS|KQ)", ticker):
                continue
        elif currency == "USD":
            if not re.fullmatch(r"[A-Z0-9.^=-]+", ticker):
                continue
        else:
            continue

        ticker_urls[node_id] = (
            "https://finance.yahoo.com/quote/"
            f"{quote(ticker, safe='.-^=')}/chart/"
        )

    return TREEMAP_COMPONENT(
        figure=json.loads(fig.to_json()),
        ticker_urls=ticker_urls,
        height=height,
        key="portfolio_clickable_treemap",
    )


# ---------------------------------------------------------
# 배치 시세 수집 및 캐싱 함수
# ---------------------------------------------------------
@st.cache_data(ttl=3600)
def get_exchange_rate():
    try:
        url = "https://open.er-api.com/v6/latest/USD"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        response = urllib.request.urlopen(req)
        data = json.loads(response.read().decode("utf-8"))
        return round(float(data["rates"]["KRW"]), 2)
    except Exception:
        return 1350.0


def fetch_live_exchange_rate():
    try:
        ticker = yf.Ticker("KRW=X")
        price = ticker.fast_info.get("lastPrice") or ticker.fast_info.get("previousClose")
        if price:
            return round(float(price), 2)
        df = ticker.history(period="1d")
        if not df.empty:
            return round(float(df["Close"].iloc[-1]), 2)
        raise Exception("가격 정보를 찾을 수 없습니다.")
    except Exception:
        st.warning("환율 조회 실패. 기존 사이드바 환율을 유지합니다.")
        return st.session_state.get("live_rate_store", 1350.0)


def normalize_ticker(ticker, currency):
    """국내 주식 및 미국 주식 티커 규격화"""
    if not ticker or pd.isna(ticker) or str(ticker).strip() == "":
        return None
    t_str = str(ticker).strip().upper()
    if t_str.endswith((".KS", ".KQ")):
        return t_str
    # Korean listed securities may use numeric or alphanumeric six-character
    # codes (for example, 0049K0). Infer the .KS suffix from the code as well
    # as the currency so imported currency inconsistencies do not split it.
    if currency == "KRW" or re.fullmatch(r"\d{1,6}", t_str):
        if re.fullmatch(r"\d{1,6}", t_str):
            return f"{t_str.zfill(6)}.KS"
        if re.fullmatch(r"[A-Z0-9]{6}", t_str):
            return f"{t_str}.KS"
        # Labels such as "펀드" and "현금" are not exchange tickers. Returning
        # None keeps treemap calculations on each row's own saved price instead
        # of sharing one price across unrelated assets with the same label.
        return None
    return t_str


def find_tickers_with_conflicting_saved_prices(df, scope_column=None):
    """같은 거래일/화면 내 저장 가격이 서로 다른 티커는 계좌별 평가액으로 취급."""
    required_columns = {"formatted_ticker", "current_price"}
    if df.empty or not required_columns.issubset(df.columns):
        return set()

    group_columns = ["formatted_ticker"]
    if scope_column and scope_column in df.columns:
        group_columns.insert(0, scope_column)

    conflicts = set()
    valid_rows = df.dropna(subset=["formatted_ticker"])
    for _, group in valid_rows.groupby(group_columns, dropna=False):
        if group["current_price"].dropna().nunique() > 1:
            conflicts.add(group["formatted_ticker"].iloc[0])
    return conflicts


def is_korean_ticker(ticker):
    return str(ticker or "").upper().endswith((".KS", ".KQ"))


TREEMAP_CONFIGURATION_KEYS = (
    "treemap_l1",
    "treemap_l2",
    "treemap_l3",
    "treemap_l4",
    "treemap_color_option",
    "treemap_custom_base_date",
    "treemap_drilldown_selector",
    "tree_sort_by_col",
    "tree_sort_order",
)


def preserve_treemap_configuration():
    """시세 기준 변경 rerun으로 TREEMAP 분류/표시 설정이 초기화되지 않게 보존한다."""
    st.session_state["_treemap_configuration_snapshot"] = {
        key: st.session_state[key]
        for key in TREEMAP_CONFIGURATION_KEYS
        if key in st.session_state
    }


def restore_treemap_configuration():
    snapshot = st.session_state.pop("_treemap_configuration_snapshot", {})
    for key, value in snapshot.items():
        st.session_state[key] = value


def set_treemap_price_basis(price_basis):
    """시세 업데이트 버튼 콜백에서 위젯 생성 전에 기준 상태를 동기화한다."""
    preserve_treemap_configuration()
    use_extended_hours = price_basis == "실시간 기준"
    st.session_state["treemap_price_basis"] = price_basis
    st.session_state["_treemap_price_basis_previous"] = price_basis
    st.session_state["analysis_extended_hours_enabled"] = use_extended_hours
    st.session_state["treemap_live_tracking"] = use_extended_hours
    restore_treemap_configuration()


def sync_treemap_price_basis():
    """트리맵 위의 기준 선택 위젯과 시세 조회 설정을 동기화한다."""
    preserve_treemap_configuration()
    use_extended_hours = (
        st.session_state.get("treemap_price_basis") == "실시간 기준"
    )
    st.session_state["_treemap_price_basis_previous"] = (
        st.session_state.get("treemap_price_basis")
    )
    st.session_state["analysis_extended_hours_enabled"] = use_extended_hours
    st.session_state["treemap_live_tracking"] = use_extended_hours
    restore_treemap_configuration()


@st.cache_data(ttl=300)
def fetch_live_ticker_price(
    ticker,
    refresh_key=None,
    include_extended_hours=False,
):
    """단일 티커의 최신 시세를 가져온다."""
    if not ticker:
        return None
    try:
        t_str = str(ticker).strip().upper()
        tk = yf.Ticker(t_str)

        if t_str.endswith(".KS") or t_str.endswith(".KQ"):
            hist = tk.history(period="5d", interval="1d", prepost=False)
            if not hist.empty and not pd.isna(hist["Close"].iloc[-1]):
                return round(float(hist["Close"].iloc[-1]), 2)
            return None

        fast_info = tk.fast_info
        info = {}
        try:
            info = tk.info or {}
        except Exception:
            pass

        def get_today_intraday_price():
            try:
                intraday = tk.history(
                    period="1d",
                    interval="1m",
                    prepost=True,
                )
                if intraday.empty or "Close" not in intraday:
                    return None

                closes = intraday["Close"].dropna()
                if closes.empty:
                    return None

                index_timezone = getattr(intraday.index, "tz", None)
                if index_timezone is None:
                    return None

                latest_timestamp = pd.Timestamp(closes.index[-1])
                market_date = pd.Timestamp.now(tz=index_timezone).date()
                if latest_timestamp.date() != market_date:
                    return None

                price = float(closes.iloc[-1])
                return round(price, 2) if price > 0 else None
            except Exception:
                return None

        if include_extended_hours and not is_korean_ticker(t_str):
            market_state = str(info.get("marketState", "")).upper()
            extended_price_key = {
                "PRE": "preMarketPrice",
                "PREPRE": "preMarketPrice",
                "POST": "postMarketPrice",
                "POSTPOST": "postMarketPrice",
            }.get(market_state)
            if extended_price_key:
                extended_price = (
                    info.get(extended_price_key)
                    or fast_info.get(extended_price_key)
                )
                if (
                    extended_price is not None
                    and not pd.isna(extended_price)
                    and float(extended_price) > 0
                ):
                    return round(float(extended_price), 2)
                return get_today_intraday_price()
            if not market_state:
                return get_today_intraday_price()
            if market_state != "REGULAR":
                return None

        reg_price = (
            fast_info.get("regularMarketPrice")
            or info.get("regularMarketPrice")
        )
        if reg_price is not None and not pd.isna(reg_price) and float(reg_price) > 0:
            return round(float(reg_price), 2)

        if include_extended_hours and not is_korean_ticker(t_str):
            return get_today_intraday_price()

        try:
            hist = tk.history(period="5d", interval="1d", prepost=False)
            if not hist.empty and not pd.isna(hist["Close"].iloc[-1]):
                return round(float(hist["Close"].iloc[-1]), 2)
        except Exception:
            pass

    except Exception:
        pass
    return None


@st.cache_data(ttl=300, max_entries=32)
def fetch_batch_market_data(
    ticker_tuple,
    start_date_str,
    end_date_str,
    refresh_key=None,
):
    """배치 시세를 캐싱하고, 갱신 키 변경 또는 5분 TTL 만료 때 다시 조회."""
    tickers = [t for t in ticker_tuple if t]
    if not tickers:
        return pd.DataFrame()

    ticker_str = " ".join(list(set(tickers)))
    try:
        data = yf.download(
            ticker_str,
            start=start_date_str,
            end=end_date_str,
            group_by="ticker",
            auto_adjust=True,
            progress=False,
            prepost=False,
        )
        return data
    except Exception:
        return pd.DataFrame()


@st.cache_data(ttl=300)
def fetch_market_state(ticker, refresh_key=None):
    """미국 종목의 현재 거래 세션 상태를 조회한다."""
    if not ticker or is_korean_ticker(ticker):
        return None
    try:
        info = yf.Ticker(ticker).info or {}
    except Exception as exc:
        st.warning(
            f"{ticker} 시장 상태 조회 실패. "
            f"일간 등락률은 전일 종가 기준으로 계산합니다: {exc}"
        )
        return None
    market_state = info.get("marketState")
    return str(market_state).strip().upper() if market_state else None


def _extract_ticker_series(market_data, ticker):
    """배치 데이터프레임에서 특정 티커의 Close 시리즈를 안전하게 추출"""
    if market_data is None or market_data.empty or not ticker:
        return None
    try:
        df_ticker = market_data
        if isinstance(market_data.columns, pd.MultiIndex):
            if ticker in market_data.columns.levels[0]:
                df_ticker = market_data[ticker]
            elif ticker in market_data.columns.levels[1]:
                df_ticker = market_data.xs(ticker, axis=1, level=1)
            else:
                return None
        
        if hasattr(df_ticker.index, "tz") and df_ticker.index.tz is not None:
            df_ticker.index = df_ticker.index.tz_localize(None)

        if "Close" in df_ticker.columns:
            series = df_ticker["Close"]
        elif isinstance(df_ticker, pd.Series):
            series = df_ticker
        else:
            return None
        return series.dropna()
    except Exception:
        return None


def get_price_from_batch_data(
    market_data,
    ticker,
    target_date_str=None,
    refresh_key=None,
    require_live=False,
    include_extended_hours=False,
):
    """배치 수집된 데이터프레임에서 종가를 찾고, 필요 시 개별 실시간 시세로 fallback"""
    if not ticker:
        return None

    if require_live:
        return fetch_live_ticker_price(
            ticker,
            refresh_key=refresh_key,
            include_extended_hours=include_extended_hours,
        )

    series = _extract_ticker_series(market_data, ticker)
    if series is not None and not series.empty:
        if target_date_str:
            target_dt = pd.to_datetime(target_date_str)
            valid = series[series.index <= target_dt]
            if not valid.empty:
                return round(float(valid.iloc[-1]), 2)
        else:
            return round(float(series.iloc[-1]), 2)

    return fetch_live_ticker_price(ticker, refresh_key=refresh_key)


def _get_last_trading_day_before(m_data, ticker, target_date_dt):
    """지정 날짜 이전의 가장 최근 거래일 종가를 가져옴"""
    series = _extract_ticker_series(m_data, ticker)
    if series is None or series.empty:
        return None
    try:
        target_ts = pd.to_datetime(target_date_dt)
        valid = series[series.index <= target_ts]
        if not valid.empty:
            return float(valid.iloc[-1])
    except Exception:
        pass
    return None


def _select_daily_base_price(
    latest_close,
    prev_close,
    market_state,
    include_extended_hours,
):
    """프리·애프터마켓은 가장 최근 정규장 종가를 기준가로 사용한다."""
    if (
        include_extended_hours
        and market_state in {"PRE", "PREPRE", "POST", "POSTPOST"}
        and latest_close is not None
        and not pd.isna(latest_close)
        and latest_close > 0
    ):
        return latest_close
    return prev_close


def _get_daily_prices(
    m_data,
    ticker,
    current_db_price=None,
    allow_live=True,
    include_extended_hours=False,
    refresh_key=None,
):
    """일간 등락률 계산을 위해 평가시세와 거래 세션별 기준가를 산출."""
    series = _extract_ticker_series(m_data, ticker)
    latest_close = None
    prev_close = None

    if series is not None and not series.empty:
        if len(series) >= 2:
            latest_close = float(series.iloc[-1])
            prev_close = float(series.iloc[-2])
        elif len(series) == 1:
            latest_close = float(series.iloc[-1])

    if allow_live and (
        is_korean_ticker(ticker) or latest_close is None or prev_close is None
    ):
        try:
            tk = yf.Ticker(ticker)
            fi = tk.fast_info
            if latest_close is None:
                latest_close = fi.get("regularMarketPrice")
                if (
                    (latest_close is None or latest_close <= 0)
                    and current_db_price
                    and current_db_price > 0
                ):
                    latest_close = float(current_db_price)

            if is_korean_ticker(ticker):
                quote_prev_close = fi.get("previousClose")
                if quote_prev_close is None or pd.isna(quote_prev_close) or quote_prev_close <= 0:
                    quote_prev_close = fi.get("regularMarketPreviousClose")
                if (
                    quote_prev_close is not None
                    and not pd.isna(quote_prev_close)
                    and quote_prev_close > 0
                ):
                    prev_close = float(quote_prev_close)
            elif prev_close is None:
                prev_close = fi.get("previousClose") or fi.get("regularMarketPreviousClose")

            if prev_close is None or prev_close <= 0:
                hist = tk.history(period="5d", prepost=False)
                if not hist.empty and len(hist) >= 2:
                    latest_close = float(hist["Close"].iloc[-1])
                    prev_close = float(hist["Close"].iloc[-2])
        except Exception:
            pass

    market_state = (
        fetch_market_state(ticker, refresh_key=refresh_key)
        if allow_live and include_extended_hours and not is_korean_ticker(ticker)
        else None
    )

    live_p = (
        fetch_live_ticker_price(
            ticker,
            refresh_key=refresh_key,
            include_extended_hours=include_extended_hours,
        )
        if allow_live else None
    )
    if live_p is not None:
        eval_p = live_p
    elif current_db_price and current_db_price > 0:
        eval_p = current_db_price
    else:
        eval_p = latest_close
    base_p = _select_daily_base_price(
        latest_close,
        prev_close,
        market_state,
        include_extended_hours,
    )

    return eval_p, base_p


def get_selected_owner_date_pairs():
    """현재 선택 날짜를 반환하고, 선택 상태가 없으면 소유주별 최신 날짜를 사용한다."""
    selected_owners = st.session_state.get("treemap_sel_whose", [])
    if isinstance(selected_owners, str):
        selected_owners = [selected_owners]

    conn = get_connection()
    try:
        rows = conn.execute(
            """
            SELECT COALESCE(NULLIF(whose, ''), '본인') AS owner, record_date
            FROM portfolio
            WHERE record_date IS NOT NULL AND TRIM(record_date) != ''
            ORDER BY record_date DESC
            """
        ).fetchall()
    finally:
        conn.close()

    owner_dates = {}
    for owner, record_date in rows:
        owner = str(owner)
        record_date = str(record_date)
        owner_dates.setdefault(owner, [])
        if record_date not in owner_dates[owner]:
            owner_dates[owner].append(record_date)

    available_owners = sorted(owner_dates)
    if not is_current_user_admin:
        available_owners = [
            owner for owner in available_owners if owner == logged_in_user
        ]

    selected_owners = [
        owner for owner in selected_owners if owner in available_owners
    ]
    if not selected_owners:
        selected_owners = available_owners
        st.session_state["treemap_sel_whose"] = selected_owners

    owner_date_pairs = []
    for owner in selected_owners:
        dates = owner_dates.get(owner, [])
        if not dates:
            continue

        date_key = f"select_date_{owner}"
        persistent_date_key = f"_selected_date_{owner}"
        selected_date = st.session_state.get(date_key)
        if selected_date is None or str(selected_date) not in dates:
            selected_date = st.session_state.get(persistent_date_key)
        if selected_date is None or str(selected_date) not in dates:
            selected_date = dates[0]
        st.session_state[date_key] = selected_date
        st.session_state[persistent_date_key] = selected_date
        owner_date_pairs.append((str(owner), str(selected_date)))
    return list(dict.fromkeys(owner_date_pairs))


def update_all_prices_and_rate_batch(
    curr_rate,
    owner_date_pairs=None,
    include_extended_hours=False,
):
    """선택한 소유주·기준일의 가격과 환율만 업데이트한다."""
    conn = get_connection()
    try:
        query = (
            "SELECT id, record_date, whose, ticker, currency, current_price "
            "FROM portfolio"
        )
        params = []
        if owner_date_pairs is not None:
            if not owner_date_pairs:
                return {
                    "updated_rows": 0,
                    "failed_tickers": [],
                    "skipped_tickers": [],
                }
            clauses = []
            for owner, record_date in owner_date_pairs:
                owner_condition = (
                    "COALESCE(NULLIF(whose, ''), '본인') = ?"
                    if owner == "본인" else "whose = ?"
                )
                clauses.append(
                    f"({owner_condition} AND record_date = ?)"
                )
                params.extend([owner, record_date])
            query += " WHERE " + " OR ".join(clauses)
        df = pd.read_sql(query, conn, params=params)
        if df.empty:
            return {
                "updated_rows": 0,
                "failed_tickers": [],
                "skipped_tickers": [],
            }

        df["formatted_ticker"] = df.apply(
            lambda r: normalize_ticker(r["ticker"], r["currency"]), axis=1
        )
        valid_tickers = tuple(df["formatted_ticker"].dropna().unique().tolist())

        today = datetime.now()
        start_date_str = (today - timedelta(days=10)).strftime("%Y-%m-%d")
        end_date_str = (today + timedelta(days=2)).strftime("%Y-%m-%d")

        market_data = fetch_batch_market_data(
            valid_tickers,
            start_date_str,
            end_date_str,
        )

        price_cache = {}
        skipped_tickers = []
        for f_ticker in valid_tickers:
            is_kr = is_korean_ticker(f_ticker)
            if not is_kr:
                live_p = fetch_live_ticker_price(
                    f_ticker,
                    include_extended_hours=include_extended_hours,
                )
                price_cache[f_ticker] = live_p
            else:
                batch_p = get_price_from_batch_data(
                    market_data, f_ticker, today.strftime("%Y-%m-%d")
                )
                price_cache[f_ticker] = (
                    batch_p
                    if batch_p is not None
                    else fetch_live_ticker_price(f_ticker)
                )

        cursor = conn.cursor()
        updated_count = 0
        failed_tickers = sorted(
            ticker
            for ticker in valid_tickers
            if price_cache.get(ticker) is None
        )
        
        for _, row in df.iterrows():
            p_id = row["id"]
            curr = row["currency"]
            f_ticker = row["formatted_ticker"]
            ex_rate = curr_rate if curr == "USD" else 1.0
            new_price = price_cache.get(f_ticker)

            if new_price is not None:
                cursor.execute(
                    "UPDATE portfolio SET current_price = ?, exchange_rate = ? WHERE id = ?",
                    (new_price, ex_rate, p_id),
                )
                updated_count += 1
            else:
                cursor.execute(
                    "UPDATE portfolio SET exchange_rate = ? WHERE id = ?",
                    (ex_rate, p_id),
                )

        conn.commit()
        export_backup_json()
        return {
            "updated_rows": updated_count,
            "failed_tickers": failed_tickers,
            "skipped_tickers": skipped_tickers,
        }
    finally:
        conn.close()


def format_price_update_summary(result):
    """가격 업데이트 결과에서 성공, 조회 실패, 갱신 제외 항목을 구분해 안내."""
    message = (
        "Yahoo Finance 최근 제공 시세 반영 행 "
        f"(실시간 가격 보장 아님): {result['updated_rows']}개"
    )
    for label, key in [
        ("조회 실패", "failed_tickers"),
        ("갱신 제외(계좌별 저장 가격)", "skipped_tickers"),
    ]:
        tickers = result[key]
        if tickers:
            shown_tickers = ", ".join(tickers[:10])
            remaining = len(tickers) - 10
            if remaining > 0:
                shown_tickers += f" 외 {remaining}개"
            message += f"\n{label}: {len(tickers)}개 ({shown_tickers})"
    return message


st.markdown(
    """
    <style>
    [data-testid="stMetricValue"] { font-size: 1.4rem !important; }
    [data-testid="stMetricLabel"] { font-size: 0.85rem !important; }
    </style>
""",
    unsafe_allow_html=True,
)

st.title("📈 나만의 주식/자산 관리 프로그램")

st.sidebar.header("💱 환율 정보")
if "live_rate_store" not in st.session_state:
    st.session_state.live_rate_store = get_exchange_rate()

current_rate = st.sidebar.number_input(
    "현재 원/달러 환율 (KRW/USD)", value=st.session_state.live_rate_store, step=1.0
)

st.sidebar.markdown("---")
st.sidebar.caption(
    "기본 시세는 정규장 기준입니다. 선택 시점 업데이트에서 미국 종목의 "
    "프리·애프터 호가를 별도로 반영할 수 있습니다."
)

if st.sidebar.button("🧹 시세 캐시 비우기"):
    st.cache_data.clear()
    st.session_state.live_rate_store = fetch_live_exchange_rate()
    st.sidebar.success(
        "캐시를 비우고 환율을 조회했습니다. 시점별 보유 현황에서 "
        "현재 선택된 날짜(선택 전이면 소유주별 최신 날짜)를 기준으로 "
        "시세를 갱신하세요."
    )

selected_snapshot_pairs = get_selected_owner_date_pairs()
if selected_snapshot_pairs:
    selected_snapshot_label = ", ".join(
        f"{owner} · {record_date}" for owner, record_date in selected_snapshot_pairs
    )
    st.sidebar.caption(f"시세 갱신 대상: {selected_snapshot_label}")
else:
    st.sidebar.caption(
        "업데이트할 자산 데이터가 없습니다."
    )

if st.sidebar.button(
    "⚡ 선택 시점의 시세 및 환율 업데이트",
    disabled=not selected_snapshot_pairs,
):
    with st.spinner("선택한 소유주·기준 날짜의 시세를 업데이트 중..."):
        st.session_state["analysis_extended_hours_enabled"] = False
        st.cache_data.clear()
        target_rate = fetch_live_exchange_rate()
        st.session_state.live_rate_store = target_rate
        update_result = update_all_prices_and_rate_batch(
            target_rate, selected_snapshot_pairs
        )
        summary = (
            f"환율: {target_rate}원\n"
            f"대상: {selected_snapshot_label}\n"
            f"{format_price_update_summary(update_result)}"
        )
        if update_result["failed_tickers"] or update_result["skipped_tickers"]:
            st.sidebar.warning(summary)
        else:
            st.sidebar.success(summary)

def load_treemap_user_preferences(username):
    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT conditions_json FROM treemap_user_preferences WHERE username = ?",
            (username,),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return {}
    preferences = json.loads(row[0])
    if not isinstance(preferences, dict):
        raise ValueError("저장된 TREEMAP 조회 조건 형식이 올바르지 않습니다.")
    return preferences


def save_treemap_user_preferences(username, preferences):
    conn = get_connection()
    try:
        conn.execute(
            """
            INSERT INTO treemap_user_preferences
                (username, conditions_json, updated_at)
            VALUES (?, ?, datetime('now', 'localtime'))
            ON CONFLICT(username) DO UPDATE SET
                conditions_json = excluded.conditions_json,
                updated_at = excluded.updated_at
            """,
            (
                username,
                json.dumps(preferences, ensure_ascii=False, separators=(",", ":")),
            ),
        )
        conn.commit()
    finally:
        conn.close()


analysis_menu = "일별/시점별 보유 현황 분석"
share_analysis_menu = "계좌기준 자산 점유율"


def restore_treemap_preferences_on_menu_change():
    selected_menu = st.session_state.get("main_menu_select")
    previous_menu = st.session_state.get("_treemap_previous_menu")
    if (
        selected_menu not in (analysis_menu, share_analysis_menu)
        or previous_menu in (analysis_menu, share_analysis_menu)
    ):
        st.session_state["_treemap_previous_menu"] = selected_menu
        return

    saved_preferences = load_treemap_user_preferences(logged_in_username)
    if saved_preferences:
        preference_state_keys = {
            "treemap_sel_whose": "whose",
            "treemap_use_hist": "use_historical_price",
            "treemap_live_tracking": "live_tracking",
            "treemap_hist_date": "target_eval_date",
            "treemap_l1": "l1",
            "treemap_l2": "l2",
            "treemap_l3": "l3",
            "treemap_l4": "l4",
            "treemap_color_option": "color_option",
            "treemap_custom_base_date": "custom_base_date",
            "treemap_drilldown_selector": "drilldown",
            "tree_sort_by_col": "sort_by",
            "tree_sort_order": "sort_order",
            "treemap_share_owner_filter": "share_whose",
            "treemap_share_account_type_filter": "share_account_types",
            "treemap_share_account_filter": "share_accounts",
        }
        for state_key, saved_key in preference_state_keys.items():
            if saved_key in saved_preferences:
                value = saved_preferences[saved_key]
                if saved_key in {"target_eval_date", "custom_base_date"}:
                    value = _parse_iso_date(value)
                if value is not None:
                    st.session_state[state_key] = value
        owner_dates = saved_preferences.get("owner_dates", {})
        if isinstance(owner_dates, dict):
            for owner, selected_date in owner_dates.items():
                parsed_date = _parse_iso_date(selected_date)
                if parsed_date:
                    st.session_state[f"select_date_{owner}"] = (
                        parsed_date.strftime("%Y-%m-%d")
                    )
    st.session_state["_treemap_previous_menu"] = selected_menu


# 메뉴 항목 정의 (관리자인 경우 '관리자 페이지' 추가)
menu_options = [
    "자산 입력 및 관리",
    analysis_menu,
    share_analysis_menu,
    "💾 데이터 백업 및 복구",
]
if is_current_user_admin:
    menu_options.append("⚙️ 관리자 페이지")

menu = st.sidebar.selectbox(
    "메뉴 선택",
    menu_options,
    key="main_menu_select",
    on_change=restore_treemap_preferences_on_menu_change,
)
if "_treemap_previous_menu" not in st.session_state:
    st.session_state["_treemap_previous_menu"] = menu

# ---------------------------------------------------------
# 메뉴 1: 자산 입력 및 관리
# ---------------------------------------------------------
if menu == "자산 입력 및 관리":
    st.header("📝 자산 데이터 입력 & 수정")
    conn = get_connection()
    try:
        df_raw = pd.read_sql(
            "SELECT * FROM portfolio ORDER BY record_date DESC, id DESC", conn
        )
    finally:
        conn.close()

    # --- [권한 제어 필터링] 관리자가 아니면 본인 데이터만 수정/조회 가능하도록 필터 ---
    if not is_current_user_admin:
        df_raw = df_raw[df_raw["whose"] == logged_in_user].copy()

    st.subheader("🔄 일괄 업데이트 설정")
    selected_snapshot_pairs = get_selected_owner_date_pairs()
    if selected_snapshot_pairs:
        st.info(
            "업데이트 대상: "
            + ", ".join(
                f"{owner} · {record_date}"
                for owner, record_date in selected_snapshot_pairs
            )
        )
    else:
        st.warning(
            "업데이트할 자산 데이터가 없습니다."
        )
    rate_option = st.radio(
        "환율 적용 기준 선택",
        ["사이드바 지정 환율 사용", "실시간 환율 API 조회하여 사용"],
        horizontal=True
    )

    if st.button(
        "🔄 선택한 소유주·날짜의 시세로 일괄 업데이트",
        disabled=not selected_snapshot_pairs,
    ):
        with st.spinner("선택한 소유주·날짜의 시세 및 환율을 반영 중..."):
            st.session_state["analysis_extended_hours_enabled"] = False
            st.cache_data.clear()
            if "실시간" in rate_option:
                target_rate = fetch_live_exchange_rate()
                st.session_state.live_rate_store = target_rate
            else:
                target_rate = current_rate

            update_result = update_all_prices_and_rate_batch(
                target_rate, selected_snapshot_pairs
            )
            summary = (
                f"적용 환율: {target_rate}원\n"
                "대상: "
                + ", ".join(
                    f"{owner} · {record_date}"
                    for owner, record_date in selected_snapshot_pairs
                )
                + "\n"
                f"{format_price_update_summary(update_result)}"
            )
            if update_result["failed_tickers"] or update_result["skipped_tickers"]:
                st.warning(summary)
            else:
                st.success(summary)

    st.markdown("---")
    mode = st.radio(
        "작업 선택",
        [
            "🖥️ 웹 화면 직접 수정/편집 (추천)",
            "신규 데이터 개별 추가",
            "엑셀 파일로 일괄 추가",
            "🗑 데이터 삭제 관리",
        ],
        horizontal=True,
    )

    if mode == "🖥️ 웹 화면 직접 수정/편집 (추천)":
        st.subheader("🖥 웹 스프레드시트 편집기 (직접 수정/행 추가/선택 삭제)")
        
        st.info("💡 **사용 방법**: 아래 표에서 셀을 직접 수정하거나, 체크박스로 삭제할 행을 선택하고, 하단 버튼으로 저장 및 삭제를 수행할 수 있습니다.")

        required_cols = [
            "record_date", "whose", "broker", "account_num", "account_type", "item_name",
            "ticker", "category1", "category2", "category3", "category4",
            "buy_price", "quantity", "current_price", "currency", "exchange_rate"
        ]

        if not df_raw.empty:
            edit_df = df_raw.copy()
        else:
            edit_df = pd.DataFrame(columns=["id"] + required_cols)

        if "select_all_flag" not in st.session_state:
            st.session_state["select_all_flag"] = False

        col_select_all1, col_select_all2, _ = st.columns([1.5, 1.5, 5])
        with col_select_all1:
            if st.button("✅ 전체 선택"):
                st.session_state["select_all_flag"] = True
                st.rerun()
        with col_select_all2:
            if st.button("⬜ 전체 해제"):
                st.session_state["select_all_flag"] = False
                st.rerun()

        default_select_val = st.session_state.get("select_all_flag", False)
        edit_df.insert(0, "선택(삭제)", default_select_val)

        edited_data = st.data_editor(
            edit_df,
            num_rows="dynamic",
            use_container_width=True,
            key="web_data_editor",
            column_config={
                "선택(삭제)": st.column_config.CheckboxColumn("선택(삭제)", help="삭제할 줄을 체크하세요"),
                "id": st.column_config.NumberColumn("ID", disabled=True),
                "record_date": st.column_config.TextColumn("기준 날짜"),
                "whose": st.column_config.TextColumn("소유자(WHOSE)"),
                "currency": st.column_config.SelectboxColumn("통화", options=["KRW", "USD"]),
            },
            hide_index=True
        )

        col_ed1, col_ed2 = st.columns([1, 1])

        with col_ed1:
            if st.button("🗑️ 선택한 행(체크박스) 일괄 삭제"):
                selected_to_delete = edited_data[edited_data["선택(삭제)"] == True]
                if not selected_to_delete.empty:
                    ids_to_delete = selected_to_delete["id"].dropna().tolist()
                    if ids_to_delete:
                        conn = get_connection()
                        try:
                            cursor = conn.cursor()
                            cursor.executemany("DELETE FROM portfolio WHERE id = ?", [(i,) for i in ids_to_delete])
                            conn.commit()
                            export_backup_json()
                            st.session_state["select_all_flag"] = False
                            st.success(f"선택한 {len(ids_to_delete)}개 항목이 성공적으로 삭제되었습니다!")
                            st.rerun()
                        finally:
                            conn.close()
                    else:
                        st.warning("새로 입력되어 ID가 없는 행은 저장 시 반영되지 않습니다.")
                else:
                    st.warning("삭제할 행의 '선택(삭제)' 체크박스를 지정해 주세요.")

        with col_ed2:
            if st.button("💾 표 수정 및 변경사항 DB에 일괄 저장"):
                save_df = edited_data.drop(columns=["선택(삭제)", "id"], errors="ignore")
                
                if "item_name" in save_df.columns:
                    save_df = save_df[save_df["item_name"].notna() & (save_df["item_name"].astype(str).str.strip() != "")]

                for col in required_cols:
                    if col not in save_df.columns:
                        save_df[col] = None

                save_df["record_date"] = save_df["record_date"].fillna(datetime.now().strftime("%Y-%m-%d"))
                save_df["whose"] = save_df["whose"].fillna(logged_in_user if not is_current_user_admin else "본인")
                save_df["currency"] = save_df["currency"].fillna("KRW")
                save_df["exchange_rate"] = pd.to_numeric(save_df["exchange_rate"], errors="coerce").fillna(1.0)
                save_df["buy_price"] = pd.to_numeric(save_df["buy_price"], errors="coerce").fillna(0.0)
                save_df["quantity"] = pd.to_numeric(save_df["quantity"], errors="coerce").fillna(0.0)
                save_df["current_price"] = pd.to_numeric(save_df["current_price"], errors="coerce").fillna(0.0)

                conn = get_connection()
                try:
                    cursor = conn.cursor()
                    
                    if is_current_user_admin:
                        cursor.execute("DELETE FROM portfolio")
                    else:
                        cursor.execute("DELETE FROM portfolio WHERE whose = ?", (logged_in_user,))

                    save_df[required_cols].to_sql("portfolio", conn, if_exists="append", index=False)
                    conn.commit()
                    export_backup_json()
                    st.session_state["select_all_flag"] = False
                    st.success("🎉 표 전체 변경사항이 성공적으로 저장되었습니다!")
                    st.rerun()
                except Exception as e:
                    conn.rollback()
                    st.error(f"저장 중 오류가 발생하여 롤백되었습니다: {e}")
                finally:
                    conn.close()

    elif mode == "신규 데이터 개별 추가":
        currency = st.selectbox("통화 단위 선택", ["KRW (원화)", "USD (달러)"])
        is_usd = "USD" in currency
        default_ex_rate = current_rate if is_usd else 1.0

        with st.form("insert_form", clear_on_submit=True):
            st.subheader(f"새로운 자산 기록 추가 ({currency})")
            col1, col2, col3, col4 = st.columns(4)
            with col1:
                record_date = st.date_input("기준 날짜").strftime("%Y-%m-%d")
                whose = st.text_input("소유자 (WHOSE)", value=logged_in_user, disabled=not is_current_user_admin)
                broker = st.text_input("금융사")
                account_num = st.text_input("계좌번호")
                account_type = st.selectbox(
                    "구분", ["연금", "일반", "ISA", "IRP", "기타"]
                )
            with col2:
                item_name = st.text_input("보유항목")
                ticker = st.text_input("종목코드/티커")
                ex_rate = st.number_input(
                    "적용 환율", value=default_ex_rate, disabled=not is_usd
                )
            with col3:
                category1 = st.text_input("분류1")
                category2 = st.text_input("분류2")
                category3 = st.text_input("분류3")
                category4 = st.text_input("분류4")
            with col4:
                buy_price = st.number_input("매입단가", min_value=0.0)
                quantity = st.number_input("개수(수량)", min_value=0.0)
                current_price = st.number_input(
                    "현재가 [0=자동수집]", min_value=0.0
                )

            submitted = st.form_submit_button("저장하기")
            if submitted:
                curr_code = "USD" if is_usd else "KRW"
                final_rate = ex_rate if is_usd else 1.0
                if current_price == 0.0 and ticker:
                    f_ticker = normalize_ticker(ticker, curr_code)
                    fetched = fetch_live_ticker_price(f_ticker)
                    if fetched:
                        current_price = fetched

                conn = get_connection()
                try:
                    cursor = conn.cursor()
                    cursor.execute(
                        """
                        INSERT INTO portfolio (record_date, whose, broker, account_num, account_type, item_name, ticker, category1, category2, category3, category4, buy_price, quantity, current_price, currency, exchange_rate)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                        (
                            record_date,
                            whose,
                            broker,
                            account_num,
                            account_type,
                            item_name,
                            ticker,
                            category1,
                            category2,
                            category3,
                            category4,
                            buy_price,
                            quantity,
                            current_price,
                            curr_code,
                            final_rate,
                        ),
                    )
                    conn.commit()
                    export_backup_json()
                    st.success("저장되었습니다.")
                    st.rerun()
                finally:
                    conn.close()

    elif mode == "엑셀 파일로 일괄 추가":
        st.subheader("📁 엑셀 / CSV 파일 업로드")
        uploaded_file = st.file_uploader("파일 선택", type=["xlsx", "csv"])
        if uploaded_file is not None:
            try:
                upload_df = (
                    pd.read_csv(uploaded_file)
                    if uploaded_file.name.endswith(".csv")
                    else pd.read_excel(uploaded_file)
                )
                
                required_cols = [
                    "record_date",
                    "whose",
                    "broker",
                    "account_num",
                    "account_type",
                    "item_name",
                    "ticker",
                    "category1",
                    "category2",
                    "category3",
                    "category4",
                    "buy_price",
                    "quantity",
                    "current_price",
                    "currency",
                    "exchange_rate",
                ]

                if "whose" not in upload_df.columns:
                    upload_df["whose"] = logged_in_user if not is_current_user_admin else "본인"

                for col in required_cols:
                    if col not in upload_df.columns:
                        upload_df[col] = None

                upload_df["record_date"] = pd.to_datetime(
                    upload_df["record_date"]
                ).dt.strftime("%Y-%m-%d")
                upload_df["currency"] = upload_df["currency"].fillna("KRW")
                upload_df["exchange_rate"] = pd.to_numeric(upload_df["exchange_rate"], errors="coerce").fillna(1.0)
                
                if not is_current_user_admin:
                    upload_df["whose"] = logged_in_user
                else:
                    upload_df["whose"] = upload_df["whose"].fillna("본인")
                    
                upload_df["buy_price"] = pd.to_numeric(upload_df["buy_price"], errors="coerce").fillna(0.0)
                upload_df["quantity"] = pd.to_numeric(upload_df["quantity"], errors="coerce").fillna(0.0)
                upload_df["current_price"] = pd.to_numeric(upload_df["current_price"], errors="coerce").fillna(0.0)

                upload_df = upload_df[upload_df["item_name"].notna() & (upload_df["item_name"].astype(str).str.strip() != "")]

                st.dataframe(upload_df[required_cols], width="stretch")

                if st.button("DB에 일괄 저장하기"):
                    conn = get_connection()
                    try:
                        upload_df[required_cols].to_sql(
                            "portfolio", conn, if_exists="append", index=False
                        )
                        conn.commit()
                        export_backup_json()
                        st.success("WHOSE 포함 일괄 저장 완료!")
                        st.rerun()
                    finally:
                        conn.close()
            except Exception as e:
                st.error(f"오류: {e}")

    elif mode == "🗑 데이터 삭제 관리":
        if not df_raw.empty:
            st.subheader("📅 날짜별 자산 데이터 삭제")
            st.caption(
                "선택한 기준일의 자산 스냅샷을 소유주별 또는 전체 소유주 기준으로 삭제합니다."
            )
            available_delete_dates = sorted(
                df_raw["record_date"].dropna().astype(str).unique().tolist(),
                reverse=True,
            )
            available_delete_owners = sorted(
                df_raw["whose"].fillna("본인").replace("", "본인").astype(str).unique().tolist()
            )
            delete_col1, delete_col2 = st.columns(2)
            with delete_col1:
                selected_delete_date = st.selectbox(
                    "삭제할 기준 날짜",
                    options=available_delete_dates,
                    key="portfolio_delete_date_selector",
                )
            with delete_col2:
                delete_owner_options = (
                    ["전체 소유주"] + available_delete_owners
                    if is_current_user_admin else [logged_in_user]
                )
                selected_delete_owner = st.selectbox(
                    "삭제할 소유주",
                    options=delete_owner_options,
                    key="portfolio_delete_owner_selector",
                )

            st.warning(
                f"삭제 대상: {selected_delete_date} · {selected_delete_owner}"
            )
            date_match_mask = (
                df_raw["record_date"].astype(str) == selected_delete_date
            )
            if selected_delete_owner != "전체 소유주":
                target_preview_owner = (
                    logged_in_user
                    if not is_current_user_admin
                    else selected_delete_owner
                )
                normalized_owners = (
                    df_raw["whose"].fillna("본인").replace("", "본인").astype(str)
                )
                date_match_mask &= normalized_owners == target_preview_owner
            st.caption(f"삭제 예정 행 수: {int(date_match_mask.sum())}개")
            confirm_date_delete = st.checkbox(
                "선택한 날짜의 자산 데이터를 삭제하겠습니다.",
                key="portfolio_delete_date_confirm",
            )
            if st.button(
                "🗑️ 선택 날짜 자산 스냅샷 삭제",
                type="primary",
                disabled=not confirm_date_delete,
            ):
                conn = get_connection()
                try:
                    cursor = conn.cursor()
                    if (
                        is_current_user_admin
                        and selected_delete_owner == "전체 소유주"
                    ):
                        cursor.execute(
                            "DELETE FROM portfolio WHERE record_date = ?",
                            (selected_delete_date,),
                        )
                    else:
                        target_owner = (
                            logged_in_user
                            if not is_current_user_admin
                            else selected_delete_owner
                        )
                        cursor.execute(
                            "DELETE FROM portfolio "
                            "WHERE record_date = ? "
                            "AND COALESCE(NULLIF(whose, ''), '본인') = ?",
                            (selected_delete_date, target_owner),
                        )
                    deleted_count = cursor.rowcount
                    conn.commit()
                    export_backup_json()
                    st.success(
                        f"{selected_delete_date} 날짜의 자산 데이터 "
                        f"{deleted_count}개 행을 삭제했습니다."
                    )
                    st.rerun()
                finally:
                    conn.close()

            st.markdown("---")
            st.subheader("🗑️ 데이터 삭제 관리 (체크박스 다중 선택 삭제)")
            st.caption("삭제를 원하시는 데이터 행의 **'삭제 선택'** 체크박스를 클릭한 후 아래 삭제 버튼을 눌러주세요.")

            del_df = df_raw.copy()
            del_df.insert(0, "삭제 선택", False)

            del_edited = st.data_editor(
                del_df,
                key="delete_management_editor",
                use_container_width=True,
                column_config={
                    "삭제 선택": st.column_config.CheckboxColumn("삭제 선택", help="이 행을 삭제하려면 체크하세요"),
                    "id": st.column_config.NumberColumn("ID", disabled=True),
                },
                disabled=[col for col in del_df.columns if col != "삭제 선택"],
                hide_index=True
            )

            if st.button("❌ 체크된 선택 항목 삭제 실행", type="primary"):
                selected_del_df = del_edited[del_edited["삭제 선택"] == True]
                if not selected_del_df.empty:
                    ids_to_delete = selected_del_df["id"].tolist()
                    conn = get_connection()
                    try:
                        cursor = conn.cursor()
                        cursor.executemany("DELETE FROM portfolio WHERE id = ?", [(i,) for i in ids_to_delete])
                        conn.commit()
                        export_backup_json()
                        st.success(f"총 {len(ids_to_delete)}개 항목이 성공적으로 삭제되었습니다!")
                        st.rerun()
                    finally:
                        conn.close()
                else:
                    st.warning("삭제할 항목을 최소 1개 이상 체크해 주세요.")
        else:
            st.info("삭제할 데이터가 없습니다.")

    st.markdown("---")
    st.dataframe(df_raw, width="stretch")

# ---------------------------------------------------------
# 메뉴 2: 일별/시점별 보유 현황 분석
# ---------------------------------------------------------
elif menu == "일별/시점별 보유 현황 분석":
    chart_click = st.session_state.get("portfolio_clickable_treemap")
    if isinstance(chart_click, dict):
        click_event_id = chart_click.get("event_id")
        last_click_state_key = "_treemap_last_processed_chart_click"
        if (
            click_event_id
            and click_event_id != st.session_state.get(last_click_state_key)
        ):
            st.session_state[last_click_state_key] = click_event_id
            clicked_node_id = chart_click.get("id")
            if clicked_node_id == "Root":
                clicked_drill_path = "🌐 전체 (Root - 100% 점유)"
            else:
                clicked_drill_path = st.session_state.get(
                    "_treemap_chart_drilldown_paths", {}
                ).get(clicked_node_id)
            if clicked_drill_path:
                st.session_state["treemap_drilldown_selector"] = (
                    clicked_drill_path
                )

    st.header("🔍 시점별 자산 보유 현황")
    update_notice = st.session_state.pop(
        "_analysis_snapshot_update_notice", None
    )
    if update_notice:
        show_notice = (
            st.warning if update_notice["has_issues"] else st.success
        )
        show_notice(update_notice["message"])

    conn = get_connection()
    try:
        df = pd.read_sql("SELECT * FROM portfolio", conn)
    finally:
        conn.close()

    if df.empty:
        st.info("데이터가 없습니다.")
    else:
        df["whose"] = df["whose"].fillna("본인").replace("", "본인")
        available_whose_list = sorted(df["whose"].unique())
        
        # --- [권한 제어 필터링] 관리자가 아니면 본인 데이터만 분석 목록에 표시 ---
        if not is_current_user_admin:
            available_whose_list = [w for w in available_whose_list if w == logged_in_user]
            if not available_whose_list:
                st.warning(f"현재 로그인한 사용자({logged_in_user}) 명의로 등록된 자산 데이터가 없습니다.")
                st.stop()

        whose_date_map = {
            w: sorted(df[df["whose"] == w]["record_date"].unique(), reverse=True)
            for w in available_whose_list
        }

        pending_preset = st.session_state.pop("_treemap_preset_pending", None)
        if pending_preset:
            apply_treemap_preset(pending_preset, available_whose_list, whose_date_map)

        if "treemap_sel_whose" not in st.session_state:
            st.session_state["treemap_sel_whose"] = available_whose_list
        valid_whose = [
            w
            for w in st.session_state.get("treemap_sel_whose", available_whose_list)
            if w in available_whose_list
        ]
        st.session_state["treemap_sel_whose"] = (
            valid_whose if valid_whose else list(available_whose_list)
        )

        col_filter1, col_filter2, col_filter3 = st.columns([2, 2, 2])

        with col_filter1:
            selected_whose_list = st.multiselect(
                "1. 소유자(WHOSE) 선택 (복수 선택 가능)",
                options=available_whose_list,
                key="treemap_sel_whose",
            )

        if not selected_whose_list:
            st.warning("소유자(WHOSE)를 최소 1개 이상 선택해 주세요.")
        else:
            owner_selected_dates = {}
            with col_filter2:
                st.write("2. 소유자별 입력 데이터 날짜 선택")
                for w in selected_whose_list:
                    w_dates = whose_date_map.get(w, [])
                    if w_dates:
                        # 항상 각 소유주의 가장 최신 날짜(w_dates[0])를 default로 설정
                        if (f"select_date_{w}" not in st.session_state or 
                            st.session_state.get(f"select_date_{w}") not in w_dates):
                            st.session_state[f"select_date_{w}"] = w_dates[0]
                        
                        owner_selected_dates[w] = st.selectbox(
                            f"[{w}] 기준 날짜",
                            options=w_dates,
                            key=f"select_date_{w}"
                        )

            with col_filter3:
                historical_price_selected = st.session_state.get(
                    "treemap_use_hist", False
                )
                if "treemap_price_basis" not in st.session_state:
                    st.session_state["treemap_price_basis"] = (
                        "실시간 기준"
                        if st.session_state.get(
                            "analysis_extended_hours_enabled", False
                        )
                        else "정규장 기준"
                    )
                price_basis = st.session_state["treemap_price_basis"]

                use_historical_price = st.checkbox(
                    "🗓️ 특정 날짜 기준 과거 시세로 조회하기",
                    key="treemap_use_hist",
                )
                live_tracking = st.toggle(
                    "⏱ 최신 시세 Tracking (5분마다 조회)",
                    key="treemap_live_tracking",
                    disabled=(
                        use_historical_price
                        or price_basis == "실시간 기준"
                    ),
                    help=(
                        "켜두면 최신 시세와 트리맵을 5분마다 다시 조회합니다. "
                        "Yahoo Finance 제공 시세는 지연될 수 있으며, 조회 실패 종목은 "
                        "기존 표시 가격을 유지하고 실패 목록을 표시합니다. "
                        "과거 시세 조회와는 함께 사용할 수 없습니다."
                    ),
                )
                live_refresh_count = 0
                if live_tracking and not use_historical_price:
                    live_refresh_count = st_autorefresh(
                        interval=300_000,
                        key="treemap_live_price_autorefresh",
                    )
                    st.caption(
                        f"자동 갱신 중 · 화면 갱신 시각: {datetime.now().strftime('%H:%M:%S')}"
                    )
                if use_historical_price:
                    target_eval_date = st.date_input(
                        "조회 기준 시세 날짜",
                        datetime.now(),
                        key="treemap_hist_date",
                    ).strftime("%Y-%m-%d")
                else:
                    target_eval_date = None

            analysis_snapshot_pairs = [
                (owner, selected_date)
                for owner, selected_date in owner_selected_dates.items()
            ]
            if analysis_snapshot_pairs:
                st.caption(
                    "시세·환율 업데이트 대상: "
                    + ", ".join(
                        f"{owner} · {selected_date}"
                        for owner, selected_date in analysis_snapshot_pairs
                    )
                )

            sub_dfs = []
            for w, d in owner_selected_dates.items():
                w_sub = df[(df["whose"] == w) & (df["record_date"] == d)].copy()
                sub_dfs.append(w_sub)

            if sub_dfs:
                sub_df = pd.concat(sub_dfs, ignore_index=True)
            else:
                sub_df = pd.DataFrame(columns=df.columns)

            sub_df["formatted_ticker"] = sub_df.apply(
                lambda r: normalize_ticker(r["ticker"], r["currency"]), axis=1
            )
            tickers = tuple(sub_df["formatted_ticker"].dropna().unique().tolist())
            account_value_tickers = set()
            if account_value_tickers:
                st.caption(
                    "동일 티커인데 저장 가격이 계좌별로 다른 항목은 "
                    "계좌 평가액으로 간주해 행별 저장값을 유지합니다."
                )

            if use_historical_price and target_eval_date:
                with st.spinner(f"[{target_eval_date}] 배치 시세 데이터를 조회 중..."):
                    target_dt = pd.to_datetime(target_eval_date)
                    start_dt_str = (target_dt - timedelta(days=7)).strftime("%Y-%m-%d")
                    end_dt_str = (target_dt + timedelta(days=2)).strftime("%Y-%m-%d")
                    
                    m_data = fetch_batch_market_data(
                        tickers,
                        start_dt_str,
                        end_dt_str,
                    )

                    hist_price_map = {}
                    for tk in tickers:
                        hist_price_map[tk] = get_price_from_batch_data(
                            m_data, tk, target_eval_date
                        )

                    for idx, row in sub_df.iterrows():
                        tk = row["formatted_ticker"]
                        if (
                            tk in hist_price_map
                            and hist_price_map[tk] is not None
                        ):
                            sub_df.at[idx, "current_price"] = hist_price_map[tk]

            elif live_tracking and tickers:
                refresh_now = datetime.now()
                start_dt_str = (refresh_now - timedelta(days=10)).strftime("%Y-%m-%d")
                end_dt_str = (refresh_now + timedelta(days=2)).strftime("%Y-%m-%d")
                live_market_data = fetch_batch_market_data(
                    tickers,
                    start_dt_str,
                    end_dt_str,
                    refresh_key=live_refresh_count,
                )
                live_price_map = {}
                failed_tickers = []
                for ticker in tickers:
                    live_price = get_price_from_batch_data(
                        live_market_data,
                        ticker,
                        refresh_key=live_refresh_count,
                        require_live=True,
                        include_extended_hours=st.session_state.get(
                            "analysis_extended_hours_enabled", False
                        ),
                    )
                    if live_price is not None and live_price > 0:
                        live_price_map[ticker] = live_price
                    else:
                        failed_tickers.append(ticker)

                for idx, row in sub_df.iterrows():
                    ticker = row["formatted_ticker"]
                    latest_price = live_price_map.get(ticker)
                    if latest_price is not None:
                        sub_df.at[idx, "current_price"] = latest_price

                if failed_tickers:
                    st.warning(
                        f"{len(failed_tickers)}개 종목의 최신 시세를 가져오지 못해 "
                        "기존 표시 가격을 유지했습니다: "
                        + ", ".join(failed_tickers[:10])
                    )
                skipped_live_tickers = sorted(
                    account_value_tickers.intersection(tickers)
                )
                if skipped_live_tickers:
                    st.info(
                        "계좌별 저장 가격을 유지해 시세 갱신에서 제외한 종목: "
                        + ", ".join(skipped_live_tickers[:10])
                    )

            sub_df["rate_multiplier"] = sub_df.apply(
                lambda r: r["exchange_rate"] if r["currency"] == "USD" else 1.0,
                axis=1,
            )
            sub_df["매입총액(원)"] = (
                sub_df["buy_price"]
                * sub_df["quantity"]
                * sub_df["rate_multiplier"]
            )
            sub_df["평가액(원)"] = (
                sub_df["current_price"]
                * sub_df["quantity"]
                * sub_df["rate_multiplier"]
            )
            sub_df["평가손익(원)"] = sub_df["평가액(원)"] - sub_df["매입총액(원)"]

            for cat in [
                "whose",
                "category1",
                "category2",
                "category3",
                "category4",
                "account_type",
                "broker",
                "account_num",
                "item_name",
            ]:
                sub_df[cat] = sub_df[cat].fillna("미지정").replace("", "미지정")

            total_buy = sub_df["매입총액(원)"].sum()
            total_eval = sub_df["평가액(원)"].sum()
            total_profit = sub_df["평가손익(원)"].sum()
            total_rate = (total_profit / total_buy * 100) if total_buy != 0 else 0

            col1, col2, col3, col4 = st.columns(4)
            col1.metric("총 평가액 (원화)", f"{total_eval:,.0f} 원")
            col2.metric("총 매입금액 (원화)", f"{total_buy:,.0f} 원")
            col3.metric("총 평가손익 (원화)", f"{total_profit:,.0f} 원")
            col4.metric("전체 수익률", f"{total_rate:.2f} %")

            st.markdown("---")

            st.subheader("🗺️ 포트폴리오 TREEMAP 분석 (최대 4단계 계층 선택)")
            cat_options = TREEMAP_CAT_OPTIONS
            cat_keys = list(cat_options.keys())
            l234_options = ["없음"] + cat_keys

            # Default 설정: 1단계: 소유자(WHOSE), 2단계: 분류4, 3단계: 보유항목(ITEM), 4단계: 없음, 색상: 일간
            if "treemap_l1" not in st.session_state:
                st.session_state["treemap_l1"] = "소유자(WHOSE)"
            if "treemap_l2" not in st.session_state:
                st.session_state["treemap_l2"] = "분류4"
            if "treemap_l3" not in st.session_state:
                st.session_state["treemap_l3"] = "보유항목(ITEM)"
            if "treemap_l4" not in st.session_state:
                st.session_state["treemap_l4"] = "없음"
            if "treemap_color_option" not in st.session_state:
                st.session_state["treemap_color_option"] = TREEMAP_COLOR_OPTIONS[1]

            if st.session_state.get("treemap_l1") not in cat_keys:
                st.session_state["treemap_l1"] = "소유자(WHOSE)"
            if st.session_state.get("treemap_l2") not in l234_options:
                st.session_state["treemap_l2"] = "분류4"
            if st.session_state.get("treemap_l3") not in l234_options:
                st.session_state["treemap_l3"] = "보유항목(ITEM)"
            if st.session_state.get("treemap_l4") not in l234_options:
                st.session_state["treemap_l4"] = "없음"
            if st.session_state.get("treemap_color_option") not in TREEMAP_COLOR_OPTIONS:
                st.session_state["treemap_color_option"] = TREEMAP_COLOR_OPTIONS[1]

            col_t1, col_t2, col_t3, col_t4 = st.columns(4)
            with col_t1:
                l1 = st.selectbox("1단계 (최상위)", cat_keys, key="treemap_l1")
            with col_t2:
                l2 = st.selectbox("2단계", l234_options, key="treemap_l2")
            with col_t3:
                l3 = st.selectbox("3단계", l234_options, key="treemap_l3")
            with col_t4:
                l4 = st.selectbox("4단계 (최하위)", l234_options, key="treemap_l4")

            col_c1, col_c2 = st.columns([2, 1])
            with col_c1:
                color_option = st.selectbox(
                    "🗺 트리맵 색상 기준 선택",
                    TREEMAP_COLOR_OPTIONS,
                    key="treemap_color_option",
                )

            custom_base_date = None
            if "5)" in color_option:
                with col_c2:
                    custom_base_date = st.date_input(
                        "기준 날짜 선택",
                        value=datetime.now() - timedelta(days=30),
                        max_value=datetime.now(),
                        key="treemap_custom_base_date",
                    )

            preset_names = list_treemap_presets()
            st.markdown("##### 💾 분석 조건 저장 / 불러오기")
            p_col1, p_col2, p_col3, p_col4 = st.columns([2.2, 1, 2.2, 1.6])
            with p_col1:
                save_name = st.text_input(
                    "저장할 조건 이름",
                    placeholder="예: BJ_월간_계좌계층",
                    key="treemap_preset_save_name",
                )
            with p_col2:
                st.write("")
                st.write("")
                do_save = st.button("조건 저장", key="treemap_preset_save_btn")
            with p_col3:
                load_name = st.selectbox(
                    "저장된 조건 불러오기",
                    options=["(선택)"] + preset_names,
                    key="treemap_preset_load_name",
                )
            with p_col4:
                st.write("")
                st.write("")
                load_c, del_c = st.columns(2)
                with load_c:
                    do_load = st.button("불러오기", key="treemap_preset_load_btn")
                with del_c:
                    do_delete = st.button("삭제", key="treemap_preset_del_btn")

            if do_save:
                if not str(save_name).strip():
                    st.warning("저장할 조건 이름을 입력해 주세요.")
                else:
                    payload = collect_treemap_preset_payload(
                        selected_whose_list,
                        owner_selected_dates,
                        use_historical_price,
                        target_eval_date,
                        l1,
                        l2,
                        l3,
                        l4,
                        color_option,
                        custom_base_date,
                        st.session_state.get(
                            "treemap_drilldown_selector", "🌐 전체 (Root - 100% 점유)"
                        ),
                    )
                    saved = save_treemap_preset(save_name, payload)
                    if saved:
                        export_backup_json()
                        st.success(f"분석 조건을 저장했습니다: {saved}")
                        st.rerun()
                    else:
                        st.error("조건 이름에 사용할 수 없는 문자가 있습니다.")

            if do_load:
                if load_name == "(선택)":
                    st.warning("불러올 조건을 선택해 주세요.")
                else:
                    loaded = load_treemap_preset(load_name)
                    if not loaded:
                        st.error("조건 파일을 찾지 못했습니다.")
                    else:
                        st.session_state["_treemap_preset_pending"] = loaded
                        st.success(f"포트폴리오 분석 조건을 불러옵니다: {load_name}")
                        st.rerun()

            if do_delete:
                if load_name == "(선택)":
                    st.warning("삭제할 조건을 선택해 주세요.")
                elif delete_treemap_preset(load_name):
                    export_backup_json()
                    st.success(f"조건을 삭제했습니다: {load_name}")
                    st.rerun()
                else:
                    st.error("조건 파일을 찾지 못했습니다.")

            today = datetime.now()
            change_rates = []
            period_profits = []

            if color_option == "총 누적 수익률 (%)":
                color_col = "수익률(%)"
                for _, row in sub_df.iterrows():
                    buy_val = row["매입총액(원)"]
                    profit_val = row["평가손익(원)"]
                    rate_val = (profit_val / buy_val * 100) if buy_val != 0 else 0.0
                    change_rates.append(rate_val)
                    period_profits.append(profit_val)
                sub_df[color_col] = change_rates
                sub_df["선택기준_평가손익(원)"] = period_profits
            else:
                if "1) 일간" in color_option:
                    start_fetch_dt = (today - timedelta(days=10)).strftime("%Y-%m-%d")
                    target_base_dt = today - timedelta(days=1)
                elif "2) 주간" in color_option:
                    start_fetch_dt = (today - timedelta(days=20)).strftime("%Y-%m-%d")
                    target_base_dt = today - timedelta(days=7)
                elif "3) 월간" in color_option:
                    start_fetch_dt = (today - timedelta(days=50)).strftime("%Y-%m-%d")
                    first_day_of_this_month = today.replace(day=1)
                    target_base_dt = first_day_of_this_month - timedelta(days=1)
                elif "4) 연간" in color_option:
                    start_fetch_dt = (today - timedelta(days=385)).strftime("%Y-%m-%d")
                    target_base_dt = datetime(today.year - 1, 12, 31)
                elif "5) 특정" in color_option and custom_base_date:
                    start_fetch_dt = (custom_base_date - timedelta(days=10)).strftime("%Y-%m-%d")
                    target_base_dt = datetime.combine(custom_base_date, datetime.min.time())
                else:
                    start_fetch_dt = (today - timedelta(days=10)).strftime("%Y-%m-%d")
                    target_base_dt = today - timedelta(days=1)

                end_fetch_dt = (today + timedelta(days=2)).strftime("%Y-%m-%d")

                with st.spinner(f"[{color_option}] 기준 종가 배치 계산 중..."):
                    m_data = fetch_batch_market_data(
                        tickers,
                        start_fetch_dt,
                        end_fetch_dt,
                        refresh_key=live_refresh_count,
                    )

                    ticker_base_prices = {}
                    ticker_eval_prices = {}
                    is_daily = "1) 일간" in color_option
                    stored_prices = (
                        sub_df.dropna(subset=["formatted_ticker"])
                        .drop_duplicates(subset=["formatted_ticker"])
                        .set_index("formatted_ticker")["current_price"]
                        .to_dict()
                    )

                    for tk in tickers:
                        if tk:
                            if is_daily:
                                eval_p, base_p = _get_daily_prices(
                                    m_data,
                                    tk,
                                    current_db_price=stored_prices.get(tk),
                                    allow_live=live_tracking,
                                    include_extended_hours=st.session_state.get(
                                        "analysis_extended_hours_enabled",
                                        False,
                                    ),
                                    refresh_key=live_refresh_count,
                                )
                                ticker_eval_prices[tk] = eval_p
                                ticker_base_prices[tk] = base_p
                            else:
                                ticker_base_prices[tk] = _get_last_trading_day_before(m_data, tk, target_base_dt)
                                if not live_tracking:
                                    ticker_eval_prices[tk] = stored_prices.get(tk)
                                else:
                                    ticker_eval_prices[tk] = (
                                        fetch_live_ticker_price(
                                            tk,
                                            include_extended_hours=st.session_state.get(
                                                "analysis_extended_hours_enabled",
                                                False,
                                            ),
                                        )
                                    )

                    for idx, row in sub_df.iterrows():
                        f_ticker = row["formatted_ticker"]
                        curr_p = row["current_price"]
                        qty = row["quantity"]
                        ex_r = row["rate_multiplier"]
                        rate = 0.0
                        profit_amt = 0.0

                        if f_ticker:
                            eval_p = ticker_eval_prices.get(f_ticker)
                            if eval_p is None or eval_p <= 0:
                                eval_p = curr_p

                            base_price = ticker_base_prices.get(f_ticker)
                            if eval_p and base_price and float(base_price) > 0:
                                rate = round(((float(eval_p) - float(base_price)) / float(base_price)) * 100, 2)
                                profit_amt = (float(eval_p) - float(base_price)) * ex_r * qty

                        change_rates.append(rate)
                        period_profits.append(profit_amt)

                    sub_df[color_option] = change_rates
                    sub_df["선택기준_평가손익(원)"] = period_profits
                color_col = color_option

            selected_levels = [l1, l2, l3, l4]
            group_cols = []
            for lvl in selected_levels:
                if lvl != "없음":
                    c_name = cat_options[lvl]
                    if c_name not in group_cols:
                        group_cols.append(c_name)

            col_rename_map = {cat_options[k]: k for k in cat_options if cat_options[k] in group_cols}

            if "1) 일간" in color_option:
                profit_col_label = "평가손익 (일간)"
                rate_col_label = "등락율 (일간)"
            elif "2) 주간" in color_option:
                profit_col_label = "평가손익 (주간)"
                rate_col_label = "등락율 (주간)"
            elif "3) 월간" in color_option:
                profit_col_label = "평가손익 (월간)"
                rate_col_label = "등락율 (월간)"
            elif "4) 연간" in color_option:
                profit_col_label = "평가손익 (연간)"
                rate_col_label = "등락율 (연간)"
            elif "5) 특정" in color_option:
                profit_col_label = "평가손익 (지정일)"
                rate_col_label = "등락율 (지정일)"
            else:
                profit_col_label = "평가손익(원)"
                rate_col_label = "수익률(%)"

            path_options = ["🌐 전체 (Root - 100% 점유)"]
            
            if group_cols:
                path_set = set()
                for _, r in sub_df.iterrows():
                    curr_p = ""
                    for col in group_cols:
                        val = str(r[col])
                        curr_p = f"{curr_p} > {val}" if curr_p else val
                        path_set.add(curr_p)
                path_options.extend(sorted(list(path_set)))

            if st.session_state.get("treemap_drilldown_selector") not in path_options:
                st.session_state["treemap_drilldown_selector"] = path_options[0]

            col_drill1, col_drill2 = st.columns([2.5, 1.5])
            with col_drill1:
                selected_drill_path = st.selectbox(
                    "🔍 TREEMAP 계층 드릴다운 / 하위 분류 화면 선택 (그림에서 타일 클릭 가능)",
                    options=path_options,
                    key="treemap_drilldown_selector"
                )
            with col_drill2:
                st.caption(
                    "💡 그림의 타일을 클릭하면 해당 범위가 100% 기준으로 다시 계산됩니다. "
                    "보유 종목의 Yahoo Finance 차트는 Ctrl/⌘+클릭으로 열 수 있습니다."
                )

            if selected_drill_path == "🌐 전체 (Root - 100% 점유)":
                filtered_df = sub_df.copy()
                view_root_label = "🌐 전체 총합"
                active_group_cols = group_cols
                drilldown_prefix_parts = []
            else:
                path_parts = [p.strip() for p in selected_drill_path.split(">")]
                filter_mask = pd.Series(True, index=sub_df.index)
                for idx, part in enumerate(path_parts):
                    if idx < len(group_cols):
                        filter_mask &= (sub_df[group_cols[idx]].astype(str) == part)
                filtered_df = sub_df[filter_mask].copy()
                view_root_label = f"🎯 [{selected_drill_path}] 총합"
                active_group_cols = group_cols[len(path_parts):]
                drilldown_prefix_parts = path_parts

            active_total_eval = filtered_df["평가액(원)"].sum()

            st.write("📌 **현재 화면 기준 계층 요약 현황 표 (화면 점유율: 100.00% 기준)**")
            
            col_s1, col_s2 = st.columns([2, 1])
            with col_s1:
                sort_by_col = st.selectbox(
                    "📊 정렬 기준 항목 선택",
                    options=["평가액(원)", profit_col_label, rate_col_label, "점유율(%)", "구분 항목"],
                    index=0,
                    key="tree_sort_by_col"
                )
            with col_s2:
                sort_order = st.radio(
                    "정렬 순서",
                    options=["내림차순 ⬇️", "오름차순 ⬆️"],
                    horizontal=True,
                    key="tree_sort_order"
                )

            is_reverse = ("내림차순" in sort_order)

            def _tree_metrics(group_df):
                group_eval = group_df["평가액(원)"].sum()
                group_buy = group_df["매입총액(원)"].sum()
                group_profit = group_df["선택기준_평가손익(원)"].sum()
                if color_option == "총 누적 수익률 (%)":
                    group_rate = (group_profit / group_buy * 100) if group_buy != 0 else 0.0
                else:
                    past_eval = group_eval - group_profit
                    group_rate = (group_profit / past_eval * 100) if past_eval != 0 else 0.0
                group_share = (
                    (group_eval / active_total_eval * 100) if active_total_eval != 0 else 0
                )
                return group_eval, group_profit, group_rate, group_share

            def build_tree_nodes(df_sub, active_cols):
                if not active_cols:
                    return []
                curr_col = active_cols[0]
                rem_cols = active_cols[1:]
                nodes = []
                for name, group in df_sub.groupby(curr_col):
                    group_eval, group_profit, group_rate, group_share = _tree_metrics(group)
                    nodes.append({
                        "label": str(name),
                        "eval": group_eval,
                        "profit": group_profit,
                        "rate": group_rate,
                        "share": group_share,
                        "children": build_tree_nodes(group, rem_cols) if rem_cols else [],
                    })
                return nodes

            nested_nodes = build_tree_nodes(filtered_df, active_group_cols) if active_group_cols else []

            def sort_tree_nodes(nodes, target_sort_col, reverse_flag):
                key_map = {
                    "평가액(원)": lambda x: x["eval"],
                    profit_col_label: lambda x: x["profit"],
                    rate_col_label: lambda x: x["rate"],
                    "점유율(%)": lambda x: x["share"],
                    "구분 항목": lambda x: x["label"],
                }
                key_fn = key_map.get(target_sort_col, lambda x: x["eval"])
                nodes.sort(key=key_fn, reverse=reverse_flag)
                for node in nodes:
                    if node.get("children"):
                        sort_tree_nodes(node["children"], target_sort_col, reverse_flag)

            if nested_nodes:
                sort_tree_nodes(nested_nodes, sort_by_col, is_reverse)    

            total_row_profit = filtered_df["선택기준_평가손익(원)"].sum()
            total_row_buy = filtered_df["매입총액(원)"].sum()
            if color_option == "총 누적 수익률 (%)":
                total_row_rate = (total_row_profit / total_row_buy * 100) if total_row_buy != 0 else 0.0
            else:
                past_total_eval = active_total_eval - total_row_profit
                total_row_rate = (total_row_profit / past_total_eval * 100) if past_total_eval != 0 else 0.0

            flat_rows = []
            next_id = [1]
            flat_rows.append({
                "id": 0,
                "parent_id": None,
                "depth": -1,
                "has_children": bool(nested_nodes),
                "label": view_root_label,
                "eval": active_total_eval,
                "profit": total_row_profit,
                "rate": total_row_rate,
                "share": 100.0,
            })

            def flatten_nodes(nodes, parent_id, depth):
                for node in nodes:
                    row_id = next_id[0]
                    next_id[0] += 1
                    kids = node.get("children") or []
                    flat_rows.append({
                        "id": row_id,
                        "parent_id": parent_id,
                        "depth": depth,
                        "has_children": bool(kids),
                        "label": node["label"],
                        "eval": node["eval"],
                        "profit": node["profit"],
                        "rate": node["rate"],
                        "share": node["share"],
                    })
                    if kids:
                        flatten_nodes(kids, row_id, depth + 1)

            flatten_nodes(nested_nodes, 0, 0)
            render_expandable_tree_table(flat_rows, profit_col_label, rate_col_label)
            st.markdown("")

            ids, labels, parents, values = [], [], [], []
            custom_rates, custom_prices, custom_profits, custom_shares = [], [], [], []
            custom_quantities = []

            ids.append("Root")
            labels.append(view_root_label)
            parents.append("")
            values.append(active_total_eval)
            custom_rates.append(total_row_rate)
            custom_prices.append("-")
            custom_profits.append(total_row_profit)
            custom_shares.append(100.0)
            custom_quantities.append("-")

            built_nodes = set(["Root"])
            treemap_chart_nodes = {}

            if active_group_cols:
                for idx_row, row in filtered_df.iterrows():
                    current_parent = "Root"
                    current_id_path = ""
                    current_path_parts = []
                    
                    for depth, col in enumerate(active_group_cols):
                        val_str = str(row[col])
                        current_path_parts.append(val_str)
                        current_id_path = f"{current_id_path} > {val_str}" if current_id_path else val_str
                        
                        if current_id_path not in built_nodes:
                            built_nodes.add(current_id_path)
                            
                            filter_mask = pd.Series(True, index=filtered_df.index)
                            for k in range(depth + 1):
                                filter_mask &= (filtered_df[active_group_cols[k]] == row[active_group_cols[k]])
                            
                            sub_grp = filtered_df[filter_mask]
                            
                            grp_eval = sub_grp["평가액(원)"].sum()
                            grp_buy = sub_grp["매입총액(원)"].sum()
                            grp_profit = sub_grp["선택기준_평가손익(원)"].sum()
                            grp_quantity = pd.to_numeric(sub_grp["quantity"], errors="coerce").fillna(0).sum()
                            
                            if color_option == "총 누적 수익률 (%)":
                                grp_rate = (grp_profit / grp_buy * 100) if grp_buy != 0 else 0.0
                            else:
                                grp_past_eval = grp_eval - grp_profit
                                grp_rate = (grp_profit / grp_past_eval * 100) if grp_past_eval != 0 else 0.0

                            if depth == len(active_group_cols) - 1:
                                ticker_values = (
                                    sub_grp["formatted_ticker"]
                                    .dropna()
                                    .astype(str)
                                    .unique()
                                )
                                price_values = pd.to_numeric(
                                    sub_grp["current_price"], errors="coerce"
                                ).dropna().unique()
                                currency_values = (
                                    sub_grp["currency"]
                                    .dropna()
                                    .astype(str)
                                    .unique()
                                )
                                if (
                                    len(ticker_values) <= 1
                                    and len(price_values) == 1
                                    and len(currency_values) == 1
                                ):
                                    price = float(price_values[0])
                                    currency = currency_values[0]
                                    price_sym = "$" if currency == "USD" else "₩"
                                    disp_price = (
                                        f"{price_sym}{price:,.2f}"
                                        if currency == "USD"
                                        else f"{price_sym}{price:,.0f}"
                                    )
                                else:
                                    disp_price = "-"
                            else:
                                disp_price = "-"

                            ids.append(current_id_path)
                            labels.append(val_str)
                            parents.append(current_parent)
                            values.append(grp_eval)
                            custom_rates.append(grp_rate)
                            custom_prices.append(disp_price)
                            custom_profits.append(grp_profit)
                            group_share = (
                                grp_eval / active_total_eval * 100
                                if active_total_eval != 0
                                else 0.0
                            )
                            custom_shares.append(group_share)
                            custom_quantities.append(f"{grp_quantity:,.4f}".rstrip("0").rstrip("."))
                            chart_node = treemap_chart_nodes.setdefault(
                                current_id_path, {}
                            )
                            chart_node["drilldown_path"] = " > ".join(
                                drilldown_prefix_parts + current_path_parts
                            )
                            if depth == len(active_group_cols) - 1:
                                leaf_tickers = (
                                    sub_grp["formatted_ticker"]
                                    .dropna()
                                    .astype(str)
                                    .unique()
                                    .tolist()
                                )
                                leaf_currencies = (
                                    sub_grp["currency"]
                                    .dropna()
                                    .astype(str)
                                    .unique()
                                    .tolist()
                                )
                                chart_node.update({
                                    "label": val_str,
                                    "ticker": (
                                        leaf_tickers[0]
                                        if len(leaf_tickers) == 1
                                        else None
                                    ),
                                    "currency": (
                                        leaf_currencies[0]
                                        if len(leaf_currencies) == 1
                                        else None
                                    ),
                                })

                        current_parent = current_id_path

            c_rates_arr = [r for r in custom_rates if r is not None]
            max_abs_val = max(abs(min(c_rates_arr, default=1.0)), abs(max(c_rates_arr, default=1.0)), 1.0)

            if "1) 일간" in color_option:
                dynamic_range = [-min(max_abs_val, 3.0), min(max_abs_val, 3.0)]
            elif "2) 주간" in color_option or "3) 월간" in color_option:
                dynamic_range = [-min(max_abs_val, 15.0), min(max_abs_val, 15.0)]
            else:
                dynamic_range = [-min(max_abs_val, 40.0), min(max_abs_val, 40.0)]

            base_texttemplate = (
                "<b>%{label}</b><br>"
                "<span style='font-size: 14px;'>현재가 %{customdata[1]}</span><br>"
                "<span style='font-size: 14px;'>보유 수량 %{customdata[5]}</span><br>"
                "<span style='font-size: 16px;'><b>₩%{value:,.0f}</b></span><br>"
                "<span style='font-size: 14px;'><b>%{customdata[3]}</b></span>"
            )
            text_templates = [
                (
                    base_texttemplate
                    + "<br><span style='font-size: 15px; color: #FFE082;'>"
                    + "<b>%{customdata[4]:.2f}%</b></span>"
                    if share >= 2.0
                    else base_texttemplate
                )
                for share in custom_shares
            ]

            fig_treemap = go.Figure(
                go.Treemap(
                    ids=ids,
                    labels=labels,
                    parents=parents,
                    values=values,
                    branchvalues="total",
                    marker=dict(
                        colors=custom_rates,
                        colorscale=[
                            [0.0, "#D32F2F"],
                            [0.5, "#455A64"],
                            [1.0, "#2E7D32"],
                        ],
                        cmid=0,
                        cmin=dynamic_range[0],
                        cmax=dynamic_range[1],
                        showscale=False,
                        line=dict(color="rgba(255,255,255,0.9)", width=2),
                    ),
                    customdata=list(
                        zip(
                            custom_rates,
                            custom_prices,
                            custom_profits,
                            [f"{rate:+,.2f}%" for rate in custom_rates],
                            custom_shares,
                            custom_quantities,
                        )
                    ),
                    texttemplate=text_templates,
                    hovertemplate=(
                        "<span style='font-size: 18px;'><b>%{label}</b></span><br>"
                        "<span style='font-size: 15px;'>"
                        "• 평가금액: ₩%{value:,.0f}<br>"
                        "• 현재가: %{customdata[1]}<br>"
                        "보유 수량: %{customdata[5]}<br>"
                        f"• {profit_col_label}: ₩%{{customdata[2]:,.0f}}<br>"
                        f"• {rate_col_label}: %{{customdata[3]}}<br>"
                        "• 선택 화면 대비 점유율: %{percentRoot:.2%}<br>"
                        "• 상위 그룹 대비 점유율: %{percentParent:.2%}</span><extra></extra>"
                    ),
                    hoverlabel=dict(font_size=15),
                    textfont=dict(
                        family="Malgun Gothic, Segoe UI, sans-serif",
                        size=14,
                        color="white",
                    ),
                    insidetextfont=dict(
                        family="Malgun Gothic, Segoe UI, sans-serif",
                        size=14,
                        color="white",
                    ),
                )
            )

            fig_treemap.update_layout(
                title="",
                margin=dict(t=10, l=10, r=10, b=10),
            )

            regular_update_col, extended_update_col = st.columns(2)
            with regular_update_col:
                regular_update_clicked = st.button(
                    "⚡ 정규장 시세 및 환율 업데이트",
                    key="analysis_snapshot_price_update",
                    disabled=not analysis_snapshot_pairs,
                    on_click=set_treemap_price_basis,
                    args=("정규장 기준",),
                )
            with extended_update_col:
                extended_update_clicked = st.button(
                    "🌙 실시간 시세 업데이트 (프리·애프터 포함)",
                    key="analysis_snapshot_extended_price_update",
                    disabled=not analysis_snapshot_pairs,
                    on_click=set_treemap_price_basis,
                    args=("실시간 기준",),
                    help=(
                        "미국 종목은 현재 시장 상태가 프리마켓/애프터마켓일 때 "
                        "Yahoo Finance의 시간외 호가와 프리·애프터 포함 1분봉을 조회합니다. "
                        "둘 다 확인할 수 없으면 기존 저장 가격을 유지하고 조회 실패로 표시합니다. "
                        "국내 종목은 최신 정규장 시세를 사용합니다."
                    ),
                )

            if regular_update_clicked or extended_update_clicked:
                include_extended_hours = extended_update_clicked
                st.session_state["analysis_extended_hours_enabled"] = include_extended_hours
                update_mode = (
                    "프리·애프터 호가 우선"
                    if include_extended_hours else "정규장"
                )
                with st.spinner(
                    f"선택한 시점의 {update_mode} 시세와 환율을 업데이트 중..."
                ):
                    st.cache_data.clear()
                    target_rate = fetch_live_exchange_rate()
                    st.session_state.live_rate_store = target_rate
                    update_result = update_all_prices_and_rate_batch(
                        target_rate,
                        analysis_snapshot_pairs,
                        include_extended_hours=include_extended_hours,
                    )
                    st.session_state["_analysis_snapshot_update_notice"] = {
                        "has_issues": bool(
                            update_result["failed_tickers"]
                            or update_result["skipped_tickers"]
                        ),
                        "message": (
                            f"시세 기준: {update_mode}\n"
                            f"환율: {target_rate}원\n"
                            f"{format_price_update_summary(update_result)}"
                        ),
                    }
                st.rerun()

            basis_col, status_col = st.columns([2, 3])
            with basis_col:
                st.radio(
                    "트리맵 시세 기준",
                    options=["정규장 기준", "실시간 기준"],
                    horizontal=True,
                    key="treemap_price_basis",
                    disabled=use_historical_price,
                    on_change=sync_treemap_price_basis,
                    help=(
                        "정규장은 최신 정규장 시세를 사용하고, "
                        "실시간 기준은 프리·애프터 시장 시세를 우선 반영합니다."
                    ),
                )
            with status_col:
                if use_historical_price:
                    basis_status = "과거 시세 기준"
                elif st.session_state.get("treemap_price_basis") == "실시간 기준":
                    basis_status = "실시간 기준 (프리·애프터 우선)"
                else:
                    basis_status = "정규장 기준"
                st.caption(f"현재 트리맵 시세 기준: **{basis_status}**")

            st.caption(
                "타일 클릭 시 해당 범위가 100% 기준으로 다시 계산됩니다. "
                "보유 종목의 Yahoo Finance 차트는 Ctrl/⌘+클릭으로 열 수 있습니다."
            )
            st.session_state["_treemap_chart_drilldown_paths"] = {
                node_id: node["drilldown_path"]
                for node_id, node in treemap_chart_nodes.items()
            }
            chart_click = render_clickable_treemap(
                fig_treemap, treemap_chart_nodes
            )
            if isinstance(chart_click, dict):
                click_event_id = chart_click.get("event_id")
                last_click_state_key = "_treemap_last_processed_chart_click"
                if (
                    click_event_id
                    and click_event_id
                    != st.session_state.get(last_click_state_key)
                ):
                    st.session_state[last_click_state_key] = click_event_id
                    clicked_node_id = chart_click.get("id")
                    if clicked_node_id == "Root":
                        clicked_drill_path = path_options[0]
                    else:
                        clicked_drill_path = (
                            treemap_chart_nodes.get(clicked_node_id, {}).get(
                                "drilldown_path"
                            )
                        )
                    if (
                        clicked_drill_path in path_options
                        and clicked_drill_path != selected_drill_path
                    ):
                        st.session_state["treemap_drilldown_selector"] = (
                            clicked_drill_path
                        )
                        st.rerun()

            treemap_preferences = load_treemap_user_preferences(
                logged_in_username
            )
            treemap_preferences.update({
                    "whose": list(selected_whose_list),
                    "owner_dates": {
                        owner: selected_date
                        for owner, selected_date in owner_selected_dates.items()
                    },
                    "use_historical_price": use_historical_price,
                    "live_tracking": live_tracking,
                    "target_eval_date": target_eval_date,
                    "l1": l1,
                    "l2": l2,
                    "l3": l3,
                    "l4": l4,
                    "color_option": color_option,
                    "custom_base_date": (
                        custom_base_date.strftime("%Y-%m-%d")
                        if custom_base_date
                        else None
                    ),
                    "drilldown": selected_drill_path,
                    "sort_by": sort_by_col,
                    "sort_order": sort_order,
                })
            save_treemap_user_preferences(
                logged_in_username, treemap_preferences
            )

# ---------------------------------------------------------
# 메뉴 3: 계좌기준 자산 점유율
# ---------------------------------------------------------
elif menu == "계좌기준 자산 점유율":
    st.header("📊 계좌기준 자산 점유율")
    st.caption(
        "각 기준별 평가액을 누적 세로 막대로 비교하고, 막대 항목을 선택하면 "
        "포함된 보유종목별 금액과 점유율을 확인할 수 있습니다. "
        "평가액은 소유자별 최신 입력일 기준이며, 관리자 화면에는 BJ+SH·BJ·SH "
        "각 기준의 차트가 표시됩니다."
    )

    conn = get_connection()
    try:
        share_df = pd.read_sql(
            "SELECT * FROM portfolio ORDER BY record_date DESC, id DESC",
            conn,
        )
    finally:
        conn.close()

    if share_df.empty:
        st.info("점유율을 계산할 보유 데이터가 없습니다.")
    else:
        share_df["whose"] = (
            share_df["whose"].fillna("본인").astype(str).replace("", "본인")
        )
        if not is_current_user_admin:
            share_df = share_df[
                share_df["whose"] == logged_in_user
            ].copy()
        if share_df.empty:
            st.info("현재 계정에 연결된 자산 데이터가 없습니다.")
            st.stop()
        share_df["record_date"] = share_df["record_date"].astype(str)
        share_owners = sorted(share_df["whose"].unique().tolist())
        latest_owner_dates = (
            share_df.groupby("whose")["record_date"].max().to_dict()
        )
        latest_share_df = share_df[
            share_df["record_date"].eq(share_df["whose"].map(latest_owner_dates))
        ].copy(        )

        share_scope_specs = []
        if is_current_user_admin:
            share_scope_specs = [
                ("BJ+SH 전체", ("BJ", "SH")),
                ("BJ", ("BJ",)),
                ("SH", ("SH",)),
            ]
        else:
            share_scope_specs = [(logged_in_user, (logged_in_user,))]

        numeric_share_columns = (
            "quantity",
            "current_price",
            "exchange_rate",
        )
        for column in numeric_share_columns:
            latest_share_df[column] = pd.to_numeric(
                latest_share_df[column], errors="coerce"
            ).replace([float("inf"), float("-inf")], 0).fillna(0)
        latest_share_df["currency"] = (
            latest_share_df["currency"]
            .fillna("KRW")
            .astype(str)
            .str.strip()
            .str.upper()
        )
        latest_share_df["평가액(원)"] = (
            latest_share_df["quantity"]
            * latest_share_df["current_price"]
            * latest_share_df["exchange_rate"].where(
                latest_share_df["currency"] == "USD", 1.0
            )
        )
        latest_share_df["평가액(원)"] = latest_share_df[
            "평가액(원)"
        ].replace([float("inf"), float("-inf")], 0).fillna(0)
        for column in (
            "account_type",
            "account_num",
            "item_name",
            "category2",
            "category3",
            "category4",
        ):
            latest_share_df[column] = (
                latest_share_df[column]
                .fillna("미지정")
                .astype(str)
                .replace("", "미지정")
            )
        latest_share_df["_share_account_key"] = (
            latest_share_df["whose"].astype(str)
            + " · "
            + latest_share_df["account_num"].astype(str)
        )

        def available_share_values(frame, column):
            return sorted(frame[column].dropna().astype(str).unique().tolist())

        def prepare_share_filter(state_key, available_values):
            if state_key not in st.session_state:
                st.session_state[state_key] = list(available_values)
            else:
                st.session_state[state_key] = [
                    value
                    for value in st.session_state[state_key]
                    if value in available_values
                ]

        share_filter_cols = st.columns(3)
        share_owner_options = available_share_values(
            latest_share_df, "whose"
        )
        prepare_share_filter(
            "treemap_share_owner_filter", share_owner_options
        )
        with share_filter_cols[0]:
            selected_share_owners = st.multiselect(
                "WHOSE 필터",
                options=share_owner_options,
                key="treemap_share_owner_filter",
            )
        owner_filtered_share_df = latest_share_df[
            latest_share_df["whose"].isin(selected_share_owners)
        ]
        account_type_options = available_share_values(
            owner_filtered_share_df, "account_type"
        )
        prepare_share_filter(
            "treemap_share_account_type_filter", account_type_options
        )
        with share_filter_cols[1]:
            selected_share_account_types = st.multiselect(
                "계좌유형 필터 (일반/연금)",
                options=account_type_options,
                key="treemap_share_account_type_filter",
            )

        typed_share_df = owner_filtered_share_df[
            owner_filtered_share_df["account_type"].isin(
                selected_share_account_types
            )
        ]
        share_account_options = available_share_values(
            typed_share_df, "_share_account_key"
        )
        prepare_share_filter(
            "treemap_share_account_filter", share_account_options
        )
        with share_filter_cols[2]:
            selected_share_accounts = st.multiselect(
                "계좌 필터",
                options=share_account_options,
                key="treemap_share_account_filter",
            )

        share_chart_df = typed_share_df[
            typed_share_df["_share_account_key"].isin(selected_share_accounts)
        ].copy()
        share_chart_specs = [
            ("WHOSE", "whose"),
            ("계좌유형별 (일반/연금)", "account_type"),
            ("분류2별 (달러/원화)", "category2"),
            ("분류3별", "category3"),
            ("분류4별", "category4"),
            ("보유항목별", "item_name"),
        ]
        share_preferences = load_treemap_user_preferences(
            logged_in_username
        )
        saved_visible_categories = share_preferences.get(
            "share_visible_categories", {}
        )
        if not isinstance(saved_visible_categories, dict):
            saved_visible_categories = {}
        share_category_options = [
            title for title, _ in share_chart_specs
        ]
        applied_categories_by_scope = {}
        for scope_index, (scope_label, _) in enumerate(share_scope_specs):
            applied_key = (
                f"treemap_share_applied_categories_{scope_index}"
            )
            picker_key = (
                f"treemap_share_category_picker_{scope_index}"
            )
            if applied_key not in st.session_state:
                saved_categories = saved_visible_categories.get(
                    scope_label, share_category_options
                )
                st.session_state[applied_key] = [
                    title
                    for title in share_category_options
                    if title in saved_categories
                ]
            if picker_key not in st.session_state:
                st.session_state[picker_key] = list(
                    st.session_state[applied_key]
                )
            applied_categories_by_scope[scope_index] = list(
                st.session_state[applied_key]
            )

        with st.form("treemap_share_display_form"):
            picker_columns = st.columns(len(share_scope_specs))
            for scope_index, (scope_label, _) in enumerate(
                share_scope_specs
            ):
                with picker_columns[scope_index]:
                    st.multiselect(
                        f"{scope_label}에 표시할 분류",
                        options=share_category_options,
                        key=(
                            f"treemap_share_category_picker_"
                            f"{scope_index}"
                        ),
                    )
            display_submitted = st.form_submit_button("DISPLAY")
        if display_submitted:
            for scope_index, (scope_label, _) in enumerate(
                share_scope_specs
            ):
                applied_categories = list(
                    st.session_state[
                        f"treemap_share_category_picker_{scope_index}"
                    ]
                )
                st.session_state[
                    f"treemap_share_applied_categories_{scope_index}"
                ] = applied_categories
                applied_categories_by_scope[scope_index] = (
                    applied_categories
                )
                saved_visible_categories[scope_label] = applied_categories

        chart_height = 650
        chart_text_size = 10

        share_chart_payloads = []
        for scope_index, (scope_label, scope_owners) in enumerate(
            share_scope_specs
        ):
            scope_share_df = share_chart_df[
                share_chart_df["whose"].isin(scope_owners)
            ].copy()
            selected_categories = applied_categories_by_scope[scope_index]
            saved_visible_categories[scope_label] = selected_categories

            positive_scope_df = scope_share_df[
                scope_share_df["평가액(원)"] > 0
            ].copy()
            category_columns = dict(share_chart_specs)
            bar_traces = []
            detail_payloads = []
            chart_max_value = 0.0
            selected_specs = [
                (title, category_columns[title])
                for title in selected_categories
            ]
            for chart_title, group_column in selected_specs:
                grouped_values = (
                    positive_scope_df.groupby(
                        group_column, dropna=False
                    )["평가액(원)"]
                    .sum()
                    .reset_index()
                )
                grouped_values[group_column] = (
                    grouped_values[group_column]
                    .fillna("미지정")
                    .astype(str)
                    .replace("", "미지정")
                )
                grouped_values = (
                    grouped_values.groupby(group_column, as_index=False)[
                        "평가액(원)"
                    ]
                    .sum()
                    .sort_values("평가액(원)", ascending=False)
                    .reset_index(drop=True)
                )
                category_total = grouped_values["평가액(원)"].sum()
                chart_max_value = max(
                    chart_max_value,
                    float(category_total / 10_000_000),
                )
                for item_index, row in grouped_values.iterrows():
                    item_name = row[group_column]
                    amount = float(row["평가액(원)"])
                    amount_in_ten_millions = amount / 10_000_000
                    share_percent = (
                        amount / category_total * 100
                        if category_total > 0
                        else 0
                    )
                    show_in_legend = chart_title in (
                        "분류4별",
                        "보유항목별",
                    )
                    detail_column = (
                        "_share_account_key"
                        if group_column == "item_name"
                        else "item_name"
                    )
                    detail_label = (
                        "계좌" if group_column == "item_name" else "보유종목"
                    )
                    detail_rows = positive_scope_df[
                        positive_scope_df[group_column].astype(str)
                        == str(item_name)
                    ]
                    detail_table = (
                        detail_rows.groupby(
                            detail_column, as_index=False
                        )["평가액(원)"]
                        .sum()
                        .sort_values("평가액(원)", ascending=False)
                    )
                    detail_total = detail_table["평가액(원)"].sum()
                    scope_total = positive_scope_df["평가액(원)"].sum()
                    detail_payloads.append(
                        {
                            "category": chart_title,
                            "item": str(item_name),
                            "detail_label": detail_label,
                            "rows": [
                                {
                                    detail_label: str(detail_row[detail_column]),
                                    "금액 (천만원)": float(
                                        detail_row["평가액(원)"] / 10_000_000
                                    ),
                                    "전체 점유율 (%)": (
                                        float(
                                            detail_row["평가액(원)"]
                                            / scope_total
                                            * 100
                                        )
                                        if scope_total > 0 else 0
                                    ),
                                    "선택항목 내 점유율 (%)": (
                                        float(
                                            detail_row["평가액(원)"]
                                            / detail_total
                                            * 100
                                        )
                                        if detail_total > 0 else 0
                                    ),
                                }
                                for _, detail_row in detail_table.iterrows()
                            ],
                        }
                    )
                    bar_traces.append(
                        go.Bar(
                            x=[chart_title],
                            y=[amount_in_ten_millions],
                            name=(
                                f"{item_name} · "
                                f"{amount_in_ten_millions:,.2f}천만원 · "
                                f"{share_percent:.1f}%"
                            ),
                            customdata=[
                                [
                                    item_name,
                                    amount_in_ten_millions,
                                    share_percent,
                                ]
                            ],
                            texttemplate=(
                                "%{customdata[0]} · "
                                "%{customdata[1]:,.2f}천만원 · "
                                "%{customdata[2]:.1f}%"
                            ),
                            textposition="inside",
                            insidetextanchor="middle",
                            textfont=dict(
                                size=chart_text_size, color="#ffffff"
                            ),
                            marker=dict(
                                color=(
                                    "#1d4ed8", "#0f766e", "#92400e",
                                    "#6d28d9", "#b91c1c", "#155e75",
                                    "#3f6212", "#a21caf", "#334155",
                                    "#ea580c",
                                )[item_index % 10]
                            ),
                            legendgroup=chart_title,
                            legendgrouptitle_text=(
                                chart_title if show_in_legend else None
                            ),
                            hovertemplate=(
                                f"<b>{chart_title}</b><br>"
                                "%{customdata[0]}<br>"
                                "평가액: %{customdata[1]:,.2f}천만원<br>"
                                "점유율: %{customdata[2]:.2f}%"
                                "<extra></extra>"
                            ),
                            showlegend=show_in_legend,
                        )
                    )
            if bar_traces:
                stacked_bar = go.Figure(data=bar_traces)
                stacked_bar.update_layout(
                    barmode="stack",
                    height=chart_height,
                    margin=dict(t=20, l=16, r=250, b=56),
                    font=dict(
                        family="Malgun Gothic, Segoe UI, sans-serif",
                        size=13,
                    ),
                    xaxis=dict(
                        title="분류 기준",
                        categoryorder="array",
                        categoryarray=selected_categories,
                        tickangle=-15,
                    ),
                    yaxis=dict(
                        title="평가액 (천만원)",
                        rangemode="tozero",
                        separatethousands=True,
                        range=[
                            0,
                            chart_max_value * 1.08
                            if chart_max_value > 0 else 1,
                        ],
                    ),
                    legend=dict(
                        x=1.02,
                        y=1,
                        xanchor="left",
                        yanchor="top",
                        font=dict(size=11),
                        bgcolor="rgba(255,255,255,0.9)",
                        bordercolor="#d1d5db",
                        borderwidth=1,
                        tracegroupgap=10,
                    ),
                    uniformtext_minsize=8,
                    uniformtext_mode="show",
                    hovermode="closest",
                )
            else:
                stacked_bar = go.Figure()
                stacked_bar.update_layout(
                    height=chart_height,
                    margin=dict(t=20, l=16, r=16, b=56),
                    annotations=[
                        dict(
                            text=(
                                "표시할 분류를 선택하세요."
                                if not selected_categories
                                else "표시할 데이터가 없습니다."
                            ),
                            x=0.5,
                            y=0.5,
                            xref="paper",
                            yref="paper",
                            showarrow=False,
                            font=dict(size=16),
                        )
                    ],
                )
            share_chart_payloads.append(
                {
                    "title": scope_label,
                    "figure": json.loads(stacked_bar.to_json()),
                    "details": detail_payloads,
                }
            )

        plotly_js = get_plotlyjs()
        chart_payload_json = json.dumps(
            share_chart_payloads, ensure_ascii=False
        ).replace("<", "\\u003c")
        chart_sections = "".join(
            (
                f'<section class="share-scope">'
                f"<h2>{html.escape(chart_payload['title'])} 기준</h2>"
                f'<div id="share-chart-{index}" class="share-chart"></div>'
                f'<div id="share-detail-{index}" class="share-detail"></div>'
                "</section>"
            )
            for index, chart_payload in enumerate(share_chart_payloads)
        )
        chart_html = f"""<!doctype html>
<html><head><meta charset="utf-8">
<style>
body {{ margin: 0; color: #1f2937; font-family: Arial, sans-serif; }}
.share-scope {{ margin: 0 0 24px; }}
.share-scope h2 {{ margin: 8px 0; font-size: 20px; }}
.share-chart {{ width: 100%; height: {chart_height}px; }}
.share-detail {{ display: none; margin: 12px 0 24px; }}
.share-detail h3 {{ margin: 0 0 8px; font-size: 17px; }}
.share-detail table {{ width: 100%; border-collapse: collapse; font-size: 14px; }}
.share-detail th, .share-detail td {{
  padding: 8px 10px; border-bottom: 1px solid #d1d5db; text-align: right;
}}
.share-detail th:first-child, .share-detail td:first-child {{ text-align: left; }}
.share-detail th {{ background: #f3f4f6; }}
</style></head><body>
{chart_sections}
<script>{plotly_js}</script>
<script id="share-chart-data" type="application/json">{chart_payload_json}</script>
<script>
const chartSpecs = JSON.parse(
  document.getElementById("share-chart-data").textContent
);
function addCell(row, value, isHeader) {{
  const cell = document.createElement(isHeader ? "th" : "td");
  cell.textContent = value;
  row.appendChild(cell);
}}
function showDetails(panel, detail) {{
  panel.replaceChildren();
  panel.style.display = "block";
  const heading = document.createElement("h3");
  heading.textContent = `${{detail.category}} · ${{detail.item}} ${{detail.detail_label}} 상세`;
  panel.appendChild(heading);
  const table = document.createElement("table");
  const header = table.createTHead().insertRow();
  [
    detail.detail_label,
    "금액 (천만원)",
    "전체 점유율 (%)",
    "선택항목 내 점유율 (%)",
  ].forEach((value) => addCell(header, value, true));
  const body = table.createTBody();
  detail.rows.forEach((item) => {{
    const row = body.insertRow();
    addCell(row, item[detail.detail_label], false);
    addCell(row, Number(item["금액 (천만원)"]).toLocaleString(
      "ko-KR", {{ minimumFractionDigits: 2, maximumFractionDigits: 2 }}
    ), false);
    addCell(row, `${{item["전체 점유율 (%)"].toFixed(2)}}%`, false);
    addCell(row, `${{item["선택항목 내 점유율 (%)"].toFixed(2)}}%`, false);
  }});
  panel.appendChild(table);
}}
chartSpecs.forEach((spec, chartIndex) => {{
  const graph = document.getElementById(`share-chart-${{chartIndex}}`);
  const panel = document.getElementById(`share-detail-${{chartIndex}}`);
  const originalRange = spec.figure.layout.yaxis.range || [0, 1];
  const baseRange = originalRange[1] - originalRange[0];
  const baseFontSize = spec.figure.data[0]?.textfont?.size || 10;
  Plotly.newPlot(
    graph,
    spec.figure.data,
    spec.figure.layout,
    {{ responsive: true, displayModeBar: true, scrollZoom: true }}
  ).then((plot) => {{
    plot.on("plotly_relayout", (event) => {{
      if (event["yaxis.autorange"]) {{
        Plotly.restyle(plot, {{ "textfont.size": baseFontSize }});
        return;
      }}
      const lower = event["yaxis.range[0]"] ?? plot.layout.yaxis.range[0];
      const upper = event["yaxis.range[1]"] ?? plot.layout.yaxis.range[1];
      const visibleRange = upper - lower;
      if (visibleRange > 0 && baseRange > 0) {{
        const zoom = Math.sqrt(baseRange / visibleRange);
        const fontSize = Math.max(
          baseFontSize,
          Math.min(32, Math.round(baseFontSize * zoom))
        );
        Plotly.restyle(plot, {{ "textfont.size": fontSize }});
      }}
    }});
    plot.on("plotly_click", (event) => {{
      const point = event.points[0];
      const detail = spec.details[point.curveNumber];
      if (detail) showDetails(panel, detail);
    }});
  }});
}});
</script></body></html>"""
        components.html(
            chart_html,
            height=chart_height * len(share_chart_payloads) + 250,
            scrolling=True,
        )

        if (share_chart_df["평가액(원)"] < 0).any():
            st.caption(
                "점유율은 양수 평가액 기준이며, 음수 평가액은 차트와 비율에서 제외됩니다."
            )

        share_preferences.update({
            "share_whose": selected_share_owners,
            "share_account_types": selected_share_account_types,
            "share_accounts": selected_share_accounts,
            "share_visible_categories": saved_visible_categories,
        })
        save_treemap_user_preferences(
            logged_in_username, share_preferences
        )

# ---------------------------------------------------------
# 메뉴 4: 데이터 백업 및 복구
# ---------------------------------------------------------
elif menu == "💾 데이터 백업 및 복구":
    st.header("💾 백업 및 데이터 관리")
    
    if not is_current_user_admin:
        st.warning(f"현재 '{logged_in_user}' 계정으로 로그인되어 있습니다. 백업/복구는 전체 DB에 영향을 미칠 수 있으니 관리자 권한으로 수행하는 것을 권장합니다.")

    st.subheader("📤 데이터 내보내기 (JSON 파일 백업)")
    st.caption("💡 DB 데이터(포트폴리오, 사용자 계정 정보) 및 저장된 분석 조건(Treemap 프리셋)이 함께 백업 파일에 통합 포함됩니다.")
    json_data = export_backup_json()
    if json_data:
        st.download_button(
            label="⬇️ 백업 JSON 파일 다운로드",
            data=json_data,
            file_name="portfolio_backup.json",
            mime="application/json"
        )
    
    st.markdown("---")
    st.subheader("📥 데이터 불러오기 (JSON 파일 복원)")
    st.caption("💡 업로드 시 포트폴리오 데이터, 사용자 계정 정보, 분석 조건이 모두 자동으로 복원됩니다.")
    uploaded_json = st.file_uploader("백업 JSON 파일 업로드", type=["json"])
    
    col_restore1, col_restore2 = st.columns(2)
    with col_restore1:
        replace_mode = st.checkbox("기존 DB 전체 삭제 후 복원", value=True)
    
    if uploaded_json is not None:
        if st.button("🚀 데이터 복원 실행"):
            content = uploaded_json.read()
            count = import_backup_json(content, replace=replace_mode)
            if count >= 0:
                st.success(f"성공적으로 포트폴리오 항목({count}개), 사용자 계정 정보 및 분석 조건을 복원했습니다!")
                st.rerun()
            else:
                st.error("데이터 복원에 실패했습니다. 파일 형식을 확인해주세요.")

# ---------------------------------------------------------
# 메뉴 5: 관리자 페이지 (관리자 계정 변경 & 일반 사용자 관리)
# ---------------------------------------------------------
elif menu == "⚙️ 관리자 페이지":
    st.header("⚙️ 관리자 페이지")
    
    if not is_current_user_admin:
        st.error("관리자 권한이 있는 계정만 접근할 수 있습니다.")
        st.stop()

    tab_admin, tab_users = st.tabs(["🔑 관리자 계정 변경", "👥 일반 사용자 관리"])

    with tab_admin:
        st.subheader("🔑 관리자 아이디 및 비밀번호 변경")
        st.caption("현재 로그인된 관리자 계정의 아이디, 이름, 이메일 및 비밀번호를 변경합니다.")
        
        conn = get_connection()
        try:
            cursor = conn.cursor()
            cursor.execute("SELECT username, email, name FROM users WHERE username = ?", (logged_in_username,))
            admin_info = cursor.fetchone()
        finally:
            conn.close()

        cur_admin_id = admin_info[0] if admin_info else logged_in_username
        cur_admin_email = admin_info[1] if admin_info else "admin@example.com"
        cur_admin_name = admin_info[2] if admin_info else "관리자"

        with st.form("admin_account_form"):
            new_admin_id = st.text_input("관리자 아이디", value=cur_admin_id)
            new_admin_name = st.text_input("관리자 이름 (화면 표시용)", value=cur_admin_name)
            new_admin_email = st.text_input("관리자 이메일", value=cur_admin_email)
            new_admin_pw = st.text_input("새 비밀번호 (변경할 경우에만 입력)", type="password")
            new_admin_pw_confirm = st.text_input("새 비밀번호 확인", type="password")

            submitted = st.form_submit_button("💾 관리자 계정 정보 변경")
            if submitted:
                if not new_admin_id.strip():
                    st.error("관리자 아이디를 입력해 주세요.")
                elif new_admin_pw and (new_admin_pw != new_admin_pw_confirm):
                    st.error("새 비밀번호와 비밀번호 확인이 일치하지 않습니다.")
                else:
                    conn = get_connection()
                    try:
                        cursor = conn.cursor()
                        if new_admin_pw.strip():
                            new_hash = hash_pw(new_admin_pw.strip())
                            cursor.execute("""
                                UPDATE users 
                                SET username = ?, email = ?, name = ?, password_hash = ?
                                WHERE username = ?
                            """, (new_admin_id.strip(), new_admin_email.strip(), new_admin_name.strip(), new_hash, cur_admin_id))
                        else:
                            cursor.execute("""
                                UPDATE users 
                                SET username = ?, email = ?, name = ?
                                WHERE username = ?
                            """, (new_admin_id.strip(), new_admin_email.strip(), new_admin_name.strip(), cur_admin_id))
                        conn.commit()
                        st.success("🎉 관리자 계정 정보가 성공적으로 변경되었습니다! 변경된 아이디/비밀번호로 다시 로그인해 주세요.")
                        st.rerun()
                    except Exception as e:
                        st.error(f"계정 수정 중 오류가 발생했습니다: {e}")
                    finally:
                        conn.close()

    with tab_users:
        st.subheader("👥 일반 사용자 관리")
        
        c_u1, c_u2 = st.columns([1, 1])
        
        with c_u1:
            st.markdown("#### ➕ 신규 사용자 등록")
            with st.form("add_user_form", clear_on_submit=True):
                add_u_id = st.text_input("아이디 (로그인용)")
                add_u_name = st.text_input("이름 / 소유자명 (자산 '소유자' 연동)")
                add_u_email = st.text_input("이메일", value="user@example.com")
                add_u_pw = st.text_input("초기 비밀번호", type="password", value="1234")

                btn_add = st.form_submit_button("🚀 사용자 등록")
                if btn_add:
                    if not add_u_id.strip() or not add_u_name.strip() or not add_u_pw.strip():
                        st.error("아이디, 이름, 비밀번호를 올바르게 입력해 주세요.")
                    else:
                        conn = get_connection()
                        try:
                            cursor = conn.cursor()
                            cursor.execute("SELECT username FROM users WHERE username = ?", (add_u_id.strip(),))
                            if cursor.fetchone():
                                st.error("이미 존재하는 아이디입니다. 다른 아이디를 입력해 주세요.")
                            else:
                                pw_h = hash_pw(add_u_pw.strip())
                                cursor.execute("""
                                    INSERT INTO users (username, email, name, password_hash, is_admin)
                                    VALUES (?, ?, ?, ?, 0)
                                """, (add_u_id.strip(), add_u_email.strip(), add_u_name.strip(), pw_h))
                                conn.commit()
                                st.success(f"🎉 신규 사용자 '{add_u_name}({add_u_id})' 등록 완료!")
                                st.rerun()
                        finally:
                            conn.close()

        with c_u2:
            st.markdown("#### 🗑️ 등록된 일반 사용자 목록 및 삭제")
            conn = get_connection()
            try:
                df_users = pd.read_sql("SELECT username as 아이디, name as 이름, email as 이메일 FROM users WHERE is_admin = 0", conn)
            finally:
                conn.close()

            if not df_users.empty:
                st.dataframe(df_users, use_container_width=True, hide_index=True)
                
                user_to_del = st.selectbox("등록 해제/삭제할 사용자 선택", df_users["아이디"].tolist(), key="del_user_select")
                if st.button("❌ 선택한 사용자 계정 삭제", type="primary"):
                    conn = get_connection()
                    try:
                        cursor = conn.cursor()
                        cursor.execute("DELETE FROM users WHERE username = ?", (user_to_del,))
                        conn.commit()
                        st.success(f"🎉 사용자 '{user_to_del}' 계정이 성공적으로 삭제되었습니다.")
                        st.rerun()
                    finally:
                        conn.close()
            else:
                st.info("등록된 일반 사용자가 없습니다.")
