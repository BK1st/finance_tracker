import os
import sqlite3
import io
import html
import json
import re
import unicodedata
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st
import yfinance as yf
from plotly.colors import qualitative
from plotly.subplots import make_subplots

# -----------------------------------------------------------------------------
# 1. DB 초기화 및 관리 함수
# -----------------------------------------------------------------------------
DATA_DIR = os.path.join(os.path.dirname(__file__), '.data')
os.makedirs(DATA_DIR, exist_ok=True)
DB_FILE = os.path.join(DATA_DIR, 'asset_tracker.db')
BJ_YEAR_END_BASELINE_DATE = '2025-12-31'
BJ_PORTFOLIO_ASSUMED_FROM = '2026-07-31'


def init_db():
  conn = sqlite3.connect(DB_FILE)
  c = conn.cursor()

  c.execute('''
        CREATE TABLE IF NOT EXISTS portfolio (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            record_date TEXT,
            broker TEXT,
            account_num TEXT,
            account_name TEXT,
            account_type TEXT,
            item_name TEXT,
            ticker TEXT,
            category1 TEXT,
            category2 TEXT,
            category3 TEXT,
            category4 TEXT,
            quantity REAL,
            purchase_price REAL,
            current_price REAL,
            eval_price REAL,
            eval_profit_loss REAL,
            return_rate REAL,
            portfolio_weight REAL,
            currency TEXT,
            whose TEXT
        )
    ''')

  c.execute('PRAGMA table_info(portfolio)')
  existing_cols = [col[1] for col in c.fetchall()]

  new_cols = {
      'account_name': 'TEXT',
      'purchase_price': 'REAL',
      'eval_price': 'REAL',
      'eval_profit_loss': 'REAL',
      'return_rate': 'REAL',
      'portfolio_weight': 'REAL',
      'whose': 'TEXT'
  }

  for col, dtype in new_cols.items():
    if col not in existing_cols:
      c.execute(f'ALTER TABLE portfolio ADD COLUMN {col} {dtype}')

  c.execute('''
        CREATE TABLE IF NOT EXISTS initial_principal (
            account_num TEXT PRIMARY KEY,
            broker TEXT,
            initial_amount REAL
        )
    ''')

  c.execute('''
        CREATE TABLE IF NOT EXISTS account_year_end_value (
            account_num TEXT PRIMARY KEY,
            broker TEXT,
            baseline_date TEXT NOT NULL,
            baseline_amount REAL NOT NULL
        )
    ''')

  c.execute('''
        CREATE TABLE IF NOT EXISTS cash_flow (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            trans_date TEXT,
            account_num TEXT,
            flow_type TEXT,
            amount REAL,
            note TEXT
        )
    ''')

  c.execute('''
        CREATE TABLE IF NOT EXISTS account_alias (
            account_num TEXT PRIMARY KEY,
            alias TEXT
        )
    ''')

  c.execute('''
        CREATE TABLE IF NOT EXISTS query_conditions (
            page TEXT PRIMARY KEY,
            conditions_json TEXT NOT NULL,
            updated_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
        )
    ''')

  # 종목 분류 마스터 테이블 (백업 시 함께 보존)
  c.execute('''
        CREATE TABLE IF NOT EXISTS item_category (
            ticker TEXT,
            item_name TEXT,
            category1 TEXT,
            category2 TEXT,
            category3 TEXT,
            category4 TEXT,
            updated_at TEXT,
            PRIMARY KEY (ticker, item_name)
        )
    ''')

  conn.commit()
  conn.close()


init_db()


def sync_latest_categories_to_portfolio():
  """DB 내의 가장 최근 record_date 기준으로 모든 종목의 category1~4를 과거 전체 portfolio 및 item_category에 일괄 동기화"""
  conn = get_connection()
  c = conn.cursor()
  try:
    pf_df = pd.read_sql(
        "SELECT record_date, ticker, item_name, category1, category2, category3, category4 FROM portfolio ORDER BY record_date DESC",
        conn,
    )
    if pf_df.empty:
      conn.close()
      return

    cat_master = pd.read_sql("SELECT * FROM item_category", conn)
    master_dict = {}
    for _, row in cat_master.iterrows():
      tk_val = str(row['ticker']).strip() if pd.notna(row['ticker']) and str(row['ticker']).strip().lower() not in ['', 'nan', 'none'] else ''
      name_val = str(row['item_name']).strip() if pd.notna(row['item_name']) and str(row['item_name']).strip().lower() not in ['', 'nan', 'none'] else ''
      master_dict[(tk_val, name_val)] = (
          str(row['category1']).strip() if pd.notna(row['category1']) and str(row['category1']).strip().lower() != 'nan' else '',
          str(row['category2']).strip() if pd.notna(row['category2']) and str(row['category2']).strip().lower() != 'nan' else '',
          str(row['category3']).strip() if pd.notna(row['category3']) and str(row['category3']).strip().lower() != 'nan' else '',
          str(row['category4']).strip() if pd.notna(row['category4']) and str(row['category4']).strip().lower() != 'nan' else '',
      )

    item_cat_map = {}
    for _, row in pf_df.iterrows():
      tk = str(row['ticker']).strip() if pd.notna(row['ticker']) and str(row['ticker']).strip().lower() not in ['', 'nan', 'none'] else ''
      name = str(row['item_name']).strip() if pd.notna(row['item_name']) and str(row['item_name']).strip().lower() not in ['', 'nan', 'none'] else ''
      key = (tk, name)
      if key not in item_cat_map:
        if key in master_dict and any(master_dict[key]):
          item_cat_map[key] = master_dict[key]
        else:
          c1 = str(row['category1']).strip() if pd.notna(row['category1']) and str(row['category1']).strip().lower() != 'nan' else ''
          c2 = str(row['category2']).strip() if pd.notna(row['category2']) and str(row['category2']).strip().lower() != 'nan' else ''
          c3 = str(row['category3']).strip() if pd.notna(row['category3']) and str(row['category3']).strip().lower() != 'nan' else ''
          c4 = str(row['category4']).strip() if pd.notna(row['category4']) and str(row['category4']).strip().lower() != 'nan' else ''
          item_cat_map[key] = (c1, c2, c3, c4)

    for (tk, name), (c1, c2, c3, c4) in item_cat_map.items():
      if tk:
        c.execute(
            "UPDATE portfolio SET category1=?, category2=?, category3=?, category4=? WHERE ticker=?",
            (c1, c2, c3, c4, tk),
        )
      elif name:
        c.execute(
            "UPDATE portfolio SET category1=?, category2=?, category3=?, category4=? WHERE item_name=? AND (ticker IS NULL OR ticker='' OR ticker='nan')",
            (c1, c2, c3, c4, name),
        )
      c.execute(
          """INSERT OR REPLACE INTO item_category (ticker, item_name, category1, category2, category3, category4, updated_at) 
             VALUES (?, ?, ?, ?, ?, ?, datetime('now', 'localtime'))""",
          (tk, name, c1, c2, c3, c4),
      )
    conn.commit()
  except Exception as e:
    print(f"카테고리 자동 동기화 중 오류: {e}")
  finally:
    conn.close()


def save_item_categories(df_to_save):
  """사용자가 웹(data_editor)에서 수정한 종목 분류를 item_category 및 portfolio 전체(과거 모든 일자)에 일괄 반영"""
  conn = get_connection()
  c = conn.cursor()
  try:
    for _, row in df_to_save.iterrows():
      tk = str(row.get('ticker', '')).strip() if pd.notna(row.get('ticker')) and str(row.get('ticker')).strip().lower() not in ['', 'nan', 'none'] else ''
      name = str(row.get('item_name', '')).strip() if pd.notna(row.get('item_name')) and str(row.get('item_name')).strip().lower() not in ['', 'nan', 'none'] else ''
      c1 = str(row.get('category1', '')).strip() if pd.notna(row.get('category1')) and str(row.get('category1')).strip().lower() != 'nan' else ''
      c2 = str(row.get('category2', '')).strip() if pd.notna(row.get('category2')) and str(row.get('category2')).strip().lower() != 'nan' else ''
      c3 = str(row.get('category3', '')).strip() if pd.notna(row.get('category3')) and str(row.get('category3')).strip().lower() != 'nan' else ''
      c4 = str(row.get('category4', '')).strip() if pd.notna(row.get('category4')) and str(row.get('category4')).strip().lower() != 'nan' else ''

      if tk:
        c.execute(
            "UPDATE portfolio SET category1=?, category2=?, category3=?, category4=? WHERE ticker=?",
            (c1, c2, c3, c4, tk),
        )
      elif name:
        c.execute(
            "UPDATE portfolio SET category1=?, category2=?, category3=?, category4=? WHERE item_name=? AND (ticker IS NULL OR ticker='' OR ticker='nan')",
            (c1, c2, c3, c4, name),
        )
      c.execute(
          """INSERT OR REPLACE INTO item_category (ticker, item_name, category1, category2, category3, category4, updated_at) 
             VALUES (?, ?, ?, ?, ?, ?, datetime('now', 'localtime'))""",
          (tk, name, c1, c2, c3, c4),
      )
    conn.commit()
  except Exception as e:
    st.error(f"종목 분류 저장 중 오류: {e}")
  finally:
    conn.close()


def get_all_item_categories():
  """DB에 등록된 모든 보유 종목의 유니크 목록 및 최신 분류 정보를 반환"""
  conn = get_connection()
  pf_df = pd.read_sql(
      "SELECT record_date, ticker, item_name, category1, category2, category3, category4 FROM portfolio ORDER BY record_date DESC",
      conn,
  )
  cat_master = pd.read_sql("SELECT * FROM item_category", conn)
  conn.close()

  if pf_df.empty and cat_master.empty:
    return pd.DataFrame(columns=['ticker', 'item_name', 'category1', 'category2', 'category3', 'category4'])

  master_dict = {}
  for _, row in cat_master.iterrows():
    tk = str(row['ticker']).strip() if pd.notna(row['ticker']) and str(row['ticker']).strip().lower() not in ['', 'nan', 'none'] else ''
    name = str(row['item_name']).strip() if pd.notna(row['item_name']) and str(row['item_name']).strip().lower() not in ['', 'nan', 'none'] else ''
    master_dict[(tk, name)] = {
        'category1': str(row['category1']).strip() if pd.notna(row['category1']) and str(row['category1']).strip().lower() != 'nan' else '',
        'category2': str(row['category2']).strip() if pd.notna(row['category2']) and str(row['category2']).strip().lower() != 'nan' else '',
        'category3': str(row['category3']).strip() if pd.notna(row['category3']) and str(row['category3']).strip().lower() != 'nan' else '',
        'category4': str(row['category4']).strip() if pd.notna(row['category4']) and str(row['category4']).strip().lower() != 'nan' else '',
    }

  items_list = []
  seen = set()
  for _, row in pf_df.iterrows():
    tk = str(row['ticker']).strip() if pd.notna(row['ticker']) and str(row['ticker']).strip().lower() not in ['', 'nan', 'none'] else ''
    name = str(row['item_name']).strip() if pd.notna(row['item_name']) and str(row['item_name']).strip().lower() not in ['', 'nan', 'none'] else ''
    key = (tk, name)
    if key not in seen:
      seen.add(key)
      if key in master_dict and any(master_dict[key].values()):
        c1 = master_dict[key]['category1']
        c2 = master_dict[key]['category2']
        c3 = master_dict[key]['category3']
        c4 = master_dict[key]['category4']
      else:
        c1 = str(row['category1']).strip() if pd.notna(row['category1']) and str(row['category1']).strip().lower() != 'nan' else ''
        c2 = str(row['category2']).strip() if pd.notna(row['category2']) and str(row['category2']).strip().lower() != 'nan' else ''
        c3 = str(row['category3']).strip() if pd.notna(row['category3']) and str(row['category3']).strip().lower() != 'nan' else ''
        c4 = str(row['category4']).strip() if pd.notna(row['category4']) and str(row['category4']).strip().lower() != 'nan' else ''

      items_list.append({
          'ticker': tk,
          'item_name': name,
          'category1': c1,
          'category2': c2,
          'category3': c3,
          'category4': c4,
      })

  for (tk, name), cats in master_dict.items():
    if (tk, name) not in seen:
      items_list.append({
          'ticker': tk,
          'item_name': name,
          'category1': cats['category1'],
          'category2': cats['category2'],
          'category3': cats['category3'],
          'category4': cats['category4'],
      })

  res_df = pd.DataFrame(items_list)
  if not res_df.empty:
    res_df = res_df.sort_values(by=['ticker', 'item_name']).reset_index(drop=True)
  return res_df


# 앱 시작 시 최신 기준 동기화 자동 1회 점검
try:
  sync_latest_categories_to_portfolio()
except Exception:
  pass


def get_connection():
  return sqlite3.connect(DB_FILE)


def load_query_conditions(page):
  conn = get_connection()
  try:
    row = conn.execute(
        'SELECT conditions_json FROM query_conditions WHERE page = ?',
        (page,),
    ).fetchone()
  finally:
    conn.close()
  if row is None:
    return {}
  conditions = json.loads(row[0])
  if not isinstance(conditions, dict):
    raise ValueError(f'저장된 {page} 조회 조건 형식이 올바르지 않습니다.')
  return conditions


def save_query_conditions(page, conditions):
  conditions_json = json.dumps(
      conditions, ensure_ascii=False, separators=(',', ':')
  )
  conn = get_connection()
  try:
    conn.execute(
        '''
        INSERT INTO query_conditions (page, conditions_json, updated_at)
        VALUES (?, ?, datetime('now', 'localtime'))
        ON CONFLICT(page) DO UPDATE SET
          conditions_json = excluded.conditions_json,
          updated_at = excluded.updated_at
        ''',
        (page, conditions_json),
    )
    conn.commit()
  finally:
    conn.close()


def get_account_aliases():
  conn = get_connection()
  alias_df = pd.read_sql('SELECT * FROM account_alias', conn)
  conn.close()
  return dict(zip(alias_df['account_num'], alias_df['alias']))


def resolve_account_whose(account_num, whose, broker, alias_map):
  if pd.notna(whose) and str(whose).strip():
    return str(whose).strip()

  alias = alias_map.get(str(account_num), '')
  combined_str = f'{account_num} {alias} {broker}'
  if '소희' in combined_str or 'SH' in combined_str or 'sh' in combined_str:
    return 'SH'
  return 'BJ'


def normalize_account_num(account_num):
  if pd.isna(account_num):
    return ''
  value = unicodedata.normalize('NFKC', str(account_num)).strip()
  if value.endswith('.0') and value[:-2].isdigit():
    value = value[:-2]
  return re.sub(r'[^0-9A-Za-z가-힣]', '', value)


def normalize_cash_flow_type(flow_type):
  if pd.isna(flow_type):
    return ''
  value = unicodedata.normalize('NFKC', str(flow_type))
  return ''.join(
      char for char in value
      if not char.isspace() and unicodedata.category(char) != 'Cf'
  )


def get_display_item_name(item_name, currency, category1='', category4=''):
  """현금성 자산의 경우 통화(USD/KRW)가 명시되지 않았으면 통화명을 부가하여 구분"""
  name_str = str(item_name).strip() if pd.notna(item_name) else '현금'
  curr_norm = normalize_currency(currency)
  is_cash = (
      any(k in name_str for k in ['현금', '예수금', 'CASH', 'Cash', 'cash'])
      or str(category1).strip() in ['현금', 'CASH', '단기자금', '예수금']
      or str(category4).strip() in ['현금', 'CASH', '단기자금', '예수금']
  )
  if is_cash:
    has_usd = any(k in name_str.upper() for k in ['USD', '달러', '$'])
    has_krw = any(k in name_str for k in ['KRW', '원화', '₩', '원'])
    if curr_norm == 'USD' and not has_usd:
      return f'{name_str} (USD)'
    elif curr_norm == 'KRW' and not has_krw:
      return f'{name_str} (KRW)'
  return name_str


def normalize_currency(currency):
  if pd.isna(currency):
    return 'KRW'
  value = unicodedata.normalize('NFKC', str(currency)).strip().upper()
  compact_value = re.sub(r'\s+', '', value)
  if compact_value in {
      'USD', 'US$', '$', 'DOLLAR', 'USDOLLAR',
      'UNITEDSTATESDOLLAR', '달러', '미국달러',
  }:
    return 'USD'
  if compact_value in {'KRW', '₩', '원', '원화', '한국원'}:
    return 'KRW'
  return value


def parse_cash_flow_amount(amount):
  if pd.isna(amount):
    return np.nan
  if isinstance(amount, (int, float, np.number)):
    return float(amount)
  value = unicodedata.normalize('NFKC', str(amount)).strip()
  is_negative = value.startswith('(') and value.endswith(')')
  value = re.sub(r'(?i)KRW|[,\s₩원]', '', value)
  if is_negative:
    value = value[1:-1]
  parsed_amount = pd.to_numeric(value, errors='coerce')
  if pd.isna(parsed_amount):
    return np.nan
  return -float(parsed_amount) if is_negative else float(parsed_amount)


def build_cash_flow_index(cash_flow_df):
  if cash_flow_df.empty:
    return {}

  indexed_flows = cash_flow_df[
      ['account_num', 'trans_date', 'amount', 'flow_type']
  ].copy()
  indexed_flows['_account_num'] = indexed_flows['account_num'].map(
      normalize_account_num
  )
  indexed_flows['_trans_date'] = pd.to_datetime(
      indexed_flows['trans_date'], errors='coerce'
  )
  indexed_flows['_amount'] = indexed_flows['amount'].map(
      parse_cash_flow_amount
  )
  indexed_flows['_flow_type'] = indexed_flows['flow_type'].map(
      normalize_cash_flow_type
  )
  indexed_flows = indexed_flows[
      indexed_flows['_trans_date'].notna()
      & indexed_flows['_amount'].notna()
      & indexed_flows['_flow_type'].isin(['입금', '출금'])
  ].sort_values('_trans_date')

  cash_flow_index = {}
  for account_num, account_flows in indexed_flows.groupby(
      '_account_num', sort=False
  ):
    dates = account_flows['_trans_date'].to_numpy(dtype='datetime64[ns]')
    amounts = account_flows['_amount'].to_numpy(dtype=float)
    flow_types = account_flows['_flow_type'].to_numpy()
    deposits = np.where(flow_types == '입금', amounts, 0.0)
    withdrawals = np.where(flow_types == '출금', amounts, 0.0)
    signed_amounts = deposits - withdrawals
    cash_flow_index[account_num] = {
        'dates': dates,
        'signed_amounts': signed_amounts,
        'signed_prefix': np.concatenate(([0.0], np.cumsum(signed_amounts))),
        'deposit_prefix': np.concatenate(([0.0], np.cumsum(deposits))),
        'withdrawal_prefix': np.concatenate(
            ([0.0], np.cumsum(withdrawals))
        ),
    }
  return cash_flow_index


def cash_flow_amount_through(indexed_flows, finish_date, amount_type):
  if indexed_flows is None:
    return 0.0
  end_index = np.searchsorted(
      indexed_flows['dates'],
      np.datetime64(pd.Timestamp(finish_date), 'ns'),
      side='right',
  )
  return float(indexed_flows[f'{amount_type}_prefix'][end_index])


def cash_flow_amount_between(indexed_flows, start_date, finish_date):
  if indexed_flows is None:
    return 0.0
  dates = indexed_flows['dates']
  start_index = np.searchsorted(
      dates, np.datetime64(pd.Timestamp(start_date), 'ns'), side='right'
  )
  end_index = np.searchsorted(
      dates, np.datetime64(pd.Timestamp(finish_date), 'ns'), side='right'
  )
  if end_index <= start_index:
    return 0.0
  return float(
      indexed_flows['signed_prefix'][end_index]
      - indexed_flows['signed_prefix'][start_index]
  )


def weighted_cash_flow_amount_between(indexed_flows, start_date, finish_date):
  if indexed_flows is None:
    return 0.0
  start_ns = pd.Timestamp(start_date).value
  finish_ns = pd.Timestamp(finish_date).value
  duration_ns = finish_ns - start_ns
  if duration_ns <= 0:
    return 0.0

  dates = indexed_flows['dates']
  start_index = np.searchsorted(
      dates, np.datetime64(pd.Timestamp(start_date), 'ns'), side='right'
  )
  end_index = np.searchsorted(
      dates, np.datetime64(pd.Timestamp(finish_date), 'ns'), side='right'
  )
  if end_index <= start_index:
    return 0.0
  flow_dates_ns = dates[start_index:end_index].astype('int64')
  weights = (finish_ns - flow_dates_ns) / duration_ns
  return float(
      np.sum(indexed_flows['signed_amounts'][start_index:end_index] * weights)
  )


def build_snapshot_index(account_df):
  if account_df.empty:
    return {
        'dates': pd.DatetimeIndex([]),
        'records': {},
    }
  snapshot_records = {
      snapshot_date: snapshot_df.to_dict('records')
      for snapshot_date, snapshot_df in account_df.groupby(
          'record_date', sort=True
      )
  }
  return {
      'dates': pd.DatetimeIndex(snapshot_records.keys()),
      'records': snapshot_records,
  }


def get_snapshot_date_at_or_before(
    snapshot_index, target_date, fallback_earliest
):
  dates = snapshot_index['dates']
  if dates.empty:
    return None
  position = dates.searchsorted(pd.Timestamp(target_date), side='right') - 1
  if position < 0:
    return dates[0] if fallback_earliest else None
  return dates[position]


def build_market_price_index(market_data):
  price_index = {}
  for ticker in market_data.columns:
    prices = pd.to_numeric(market_data[ticker], errors='coerce').dropna()
    if prices.empty:
      continue
    prices = prices.sort_index()
    price_index[ticker] = {
        'dates': prices.index.to_numpy(dtype='datetime64[ns]'),
        'values': prices.to_numpy(dtype=float),
    }
  return price_index


def lookup_market_price(price_index, ticker, target_date, fallback_first=False):
  ticker_data = price_index.get(ticker)
  if ticker_data is None:
    return None
  position = np.searchsorted(
      ticker_data['dates'],
      np.datetime64(pd.Timestamp(target_date), 'ns'),
      side='right',
  ) - 1
  if position < 0:
    if not fallback_first:
      return None
    position = 0
  return float(ticker_data['values'][position])


def get_annual_baseline_date(end_date):
  end_year = pd.Timestamp(end_date).year
  return pd.Timestamp(year=end_year - 1, month=12, day=31)


def build_bj_account_performance(
    account_num, market_price_index, cash_flow_index, snapshot_index,
    baseline_amount, target_dates, end_date, frequency, query_start_date,
    summary_mode=False, selection_only=False,
    derive_baseline_from_snapshot=False,
    annual_baseline_date=None,
):
  query_start = pd.Timestamp(query_start_date)
  year_end = pd.Timestamp(
      annual_baseline_date or BJ_YEAR_END_BASELINE_DATE
  )
  baseline_snapshot_date = (
      get_snapshot_date_at_or_before(
          snapshot_index, year_end, fallback_earliest=False
      )
      if derive_baseline_from_snapshot else None
  )
  annual_baseline_available = (
      not derive_baseline_from_snapshot
      or baseline_snapshot_date is not None
  )
  annual_metrics_enabled = (
      annual_baseline_available
      and (
          not selection_only
          or derive_baseline_from_snapshot
      )
  )
  cutoff = (
      year_end
      if derive_baseline_from_snapshot and annual_baseline_available
      else (
          query_start - pd.Timedelta(days=1)
          if selection_only else pd.Timestamp(BJ_PORTFOLIO_ASSUMED_FROM)
      )
  )
  calculation_start = (
      min(query_start - pd.Timedelta(days=1), cutoff)
      if selection_only and derive_baseline_from_snapshot
      else cutoff
  )
  end_ts = pd.Timestamp(end_date)
  if not selection_only and end_ts < cutoff:
    return {}
  calendar = pd.date_range(calculation_start, end_ts, freq='D')

  if summary_mode:
    scheduled_dates = calendar[:0]
  elif frequency == '일간 (주말 제외)':
    scheduled_dates = calendar[calendar.dayofweek < 5]
  elif frequency == '주간 (매주 토요일)':
    scheduled_dates = calendar[calendar.dayofweek == 5]
  elif frequency == '월간 (매달 말일)':
    scheduled_dates = calendar[calendar.is_month_end]
  elif frequency == '연간 (매년 말일)':
    scheduled_dates = calendar[calendar.is_year_end]
  else:
    scheduled_dates = calendar

  calc_dates = set(scheduled_dates)
  calc_dates.update(
      pd.Timestamp(target_date)
      for target_date in target_dates
      if pd.Timestamp(target_date) >= calculation_start
  )
  if query_start >= calculation_start:
    calc_dates.add(query_start)
    calc_dates.add(query_start - pd.Timedelta(days=1))
  calc_dates.add(calculation_start)
  calc_dates.add(cutoff)
  calc_dates = sorted(calc_dates)

  account_num = normalize_account_num(account_num)
  account_cash_flows = cash_flow_index.get(account_num)

  def market_price(ticker, target_date):
    return lookup_market_price(market_price_index, ticker, target_date)

  def weighted_net_flow(start_date, finish_date):
    return weighted_cash_flow_amount_between(
        account_cash_flows, start_date, finish_date
    )

  def cumulative_net_flow(finish_date):
    return cash_flow_amount_between(
        account_cash_flows,
        year_end,
        finish_date,
    )

  def adjusted_return_base(opening_value, start_date, finish_date):
    return opening_value + weighted_net_flow(start_date, finish_date)

  fixed_fx_date = max(query_start, cutoff)
  fixed_fx_rate = market_price('KRW=X', fixed_fx_date)
  if fixed_fx_rate is None or fixed_fx_rate <= 0:
    fixed_fx_rate = 1350.0

  performance = {}
  previous_eval = None
  previous_eval_ex_fx = None
  previous_date = None
  cumulative_profit_ex_fx = None
  effective_baseline_amount = float(baseline_amount)
  effective_baseline_amount_ex_fx = float(baseline_amount)
  selection_start_date = (
      query_start if selection_only else max(query_start, cutoff)
  )
  selection_start_eval = None

  for target_date in calc_dates:
    snapshot_date = get_snapshot_date_at_or_before(
        snapshot_index, target_date, fallback_earliest=True
    )
    holdings = snapshot_index['records'].get(snapshot_date, [])

    fx_rate = market_price('KRW=X', target_date)
    if fx_rate is None or fx_rate <= 0:
      fx_rate = 1350.0

    total_eval = 0.0
    total_eval_ex_fx = 0.0
    for holding in holdings:
      quantity = pd.to_numeric(holding.get('quantity'), errors='coerce')
      fallback_price = pd.to_numeric(holding.get('current_price'), errors='coerce')
      quantity = float(quantity) if pd.notna(quantity) else 0.0
      fallback_price = float(fallback_price) if pd.notna(fallback_price) else 0.0
      ticker = format_ticker(holding.get('ticker'))
      price = market_price(ticker, target_date) if ticker else None
      if price is None or price <= 0:
        price = fallback_price
      currency = normalize_currency(holding.get('currency'))
      multiplier = fx_rate if currency == 'USD' else 1.0
      multiplier_ex_fx = fixed_fx_rate if currency == 'USD' else 1.0
      total_eval += quantity * price * multiplier
      total_eval_ex_fx += quantity * price * multiplier_ex_fx

    if (
        derive_baseline_from_snapshot
        and annual_baseline_available
        and target_date == cutoff
    ):
      effective_baseline_amount = total_eval
      effective_baseline_amount_ex_fx = total_eval_ex_fx

    if target_date == selection_start_date:
      selection_start_eval = (
          previous_eval
          if previous_eval is not None and previous_date < selection_start_date
          else total_eval
      )

    cumulative_profit = (
        np.nan
        if not annual_metrics_enabled or target_date < cutoff else
        total_eval
        - effective_baseline_amount
        - cumulative_net_flow(target_date)
    )
    selection_cumulative_profit = (
        total_eval
        - selection_start_eval
        - cash_flow_amount_between(
            account_cash_flows,
            selection_start_date - pd.Timedelta(days=1),
            target_date,
        )
        if selection_start_eval is not None else np.nan
    )
    selection_return_base = (
        adjusted_return_base(
            selection_start_eval,
            selection_start_date - pd.Timedelta(days=1),
            target_date,
        )
        if selection_start_eval is not None else np.nan
    )

    if target_date == cutoff or previous_eval is None or previous_date is None:
      period_profit = np.nan
      period_base = np.nan
      period_profit_ex_fx = np.nan
      period_base_ex_fx = np.nan
    else:
      period_flow = cash_flow_amount_between(
          account_cash_flows, previous_date, target_date
      )
      period_profit = total_eval - previous_eval - period_flow
      period_base = adjusted_return_base(
          previous_eval, previous_date, target_date
      )
      period_profit_ex_fx = (
          total_eval_ex_fx - previous_eval_ex_fx - period_flow
      )
      period_base_ex_fx = adjusted_return_base(
          previous_eval_ex_fx, previous_date, target_date
      )

    cumulative_return_base = (
        np.nan
        if not annual_metrics_enabled or target_date < cutoff else
        adjusted_return_base(
            effective_baseline_amount,
            year_end,
            target_date,
        )
    )

    if target_date < cutoff:
      cumulative_profit_ex_fx = cumulative_profit
    elif target_date == cutoff:
      cumulative_profit_ex_fx = (
          0.0
          if derive_baseline_from_snapshot and annual_baseline_available
          else cumulative_profit
      )
    elif target_date > cutoff:
      if cumulative_profit_ex_fx is None:
        raise RuntimeError(
            'BJ 환차손 제외 연 누적 추정치의 2026-07-31 기준값이 없습니다.'
        )
      cumulative_profit_ex_fx += period_profit_ex_fx
    else:
      cumulative_profit_ex_fx = cumulative_profit

    performance[target_date.strftime('%Y-%m-%d')] = {
        'period_profit': period_profit,
        'cumulative_profit': cumulative_profit,
        'period_base': period_base,
        'cumulative_base': cumulative_return_base,
        'selection_cumulative_profit': selection_cumulative_profit,
        'selection_base': selection_return_base,
        'period_profit_ex_fx': period_profit_ex_fx,
        'cumulative_profit_ex_fx': cumulative_profit_ex_fx,
        'period_base_ex_fx': period_base_ex_fx,
        'cumulative_base_ex_fx': (
            np.nan
            if not annual_metrics_enabled or target_date < cutoff
            else adjusted_return_base(
                effective_baseline_amount_ex_fx,
                year_end,
                target_date,
            )
        ),
    }
    previous_eval = total_eval
    previous_eval_ex_fx = total_eval_ex_fx
    previous_date = target_date

  return performance


def ensure_bj_selection_metrics(data, cumulative_profit_column, start_date):
  data = data.copy()
  selection_eval_column = (
      '총평가금액_bj_ex_fx'
      if cumulative_profit_column.endswith('_ex_fx')
      and '총평가금액_bj_ex_fx' in data.columns
      else '총평가금액'
  )
  account_rows = data[data['whose'] == 'BJ'].drop_duplicates(
      ['Date', 'account_num']
  ).copy()
  account_rows['_metric_date'] = pd.to_datetime(
      account_rows['Date'], errors='coerce'
  )
  selection_start = max(
      pd.Timestamp(start_date), pd.Timestamp(BJ_PORTFOLIO_ASSUMED_FROM)
  )
  profit_by_key = {}
  base_by_account = {}

  for account_num, rows in account_rows.groupby('account_num', dropna=False):
    rows = rows.sort_values('_metric_date')
    start_rows = rows[rows['_metric_date'] >= selection_start]
    if start_rows.empty:
      continue

    start_row = start_rows.iloc[0]
    start_profit = pd.to_numeric(
        start_row[cumulative_profit_column], errors='coerce'
    )
    start_eval = pd.to_numeric(start_row[selection_eval_column], errors='coerce')
    if pd.isna(start_profit) or pd.isna(start_eval):
      continue
    base_by_account[account_num] = float(start_eval)

    for _, row in rows.iterrows():
      current_profit = pd.to_numeric(
          row[cumulative_profit_column], errors='coerce'
      )
      if pd.notna(current_profit):
        profit_by_key[(row['Date'], account_num)] = float(
            current_profit - start_profit
        )

  data['BJ 선택구간_누적손익'] = [
      profit_by_key.get((row['Date'], row['account_num']), np.nan)
      if row['whose'] == 'BJ' else np.nan
      for _, row in data.iterrows()
  ]
  data['BJ 선택구간_기준액'] = data.apply(
      lambda row: base_by_account.get(row['account_num'], np.nan)
      if row['whose'] == 'BJ' else np.nan,
      axis=1,
  )
  return data


# -----------------------------------------------------------------------------
# 2. 티커 포맷팅 및 개선된 시세 수집 함수
# -----------------------------------------------------------------------------
def format_ticker(t):
  """연금 계좌 종목 및 국내 ETF/주식 Ticker 포맷 표준화 함수"""
  if pd.isna(t) or str(t).strip() == '' or str(t).strip().lower() == 'nan':
    return None
  t_str = str(t).strip()

  if t_str.endswith('.0'):
    t_str = t_str[:-2]

  if t_str.isdigit():
    t_str = t_str.zfill(6) + '.KS'

  return t_str


@st.cache_data(ttl=900)
def _fetch_yfinance_data(all_tickers_tuple, start_date, end_date):
  all_tickers = list(all_tickers_tuple)
  if not all_tickers:
    return pd.DataFrame()
  try:
    df = yf.download(
        all_tickers,
        start=start_date,
        end=end_date,
        progress=False,
        ignore_tz=True,
        auto_adjust=False,
    )
    if df.empty:
      raise ValueError('Yahoo Finance에서 시세 데이터를 받지 못했습니다.')

    if 'Close' in df:
      data = df['Close']
    elif 'Adj Close' in df:
      data = df['Adj Close']
    else:
      data = df

    if isinstance(data, pd.Series):
      data = data.to_frame(name=all_tickers[0])

    data = data.ffill()
    return data
  except Exception as e:
    raise RuntimeError(f'시세 데이터 수집 중 오류 발생: {e}') from e


def fetch_market_data(tickers, start_date, end_date, force_refresh=False):
  formatted_tickers = [
      format_ticker(t) for t in tickers if format_ticker(t) is not None
  ]
  all_tickers = list(set(formatted_tickers + ['KRW=X']))

  if not all_tickers:
    return pd.DataFrame()

  if force_refresh:
    _fetch_yfinance_data.clear()

  try:
    return _fetch_yfinance_data(
        tuple(sorted(all_tickers)), start_date, end_date
    )
  except RuntimeError as e:
    st.error(str(e))
    return pd.DataFrame()


@st.cache_data(ttl=60)
def _fetch_us_intraday_prices(tickers_tuple):
  tickers = list(tickers_tuple)
  if not tickers:
    return {}
  try:
    data = yf.download(
        tickers,
        period='1d',
        interval='1m',
        group_by='ticker',
        auto_adjust=False,
        prepost=True,
        progress=False,
        ignore_tz=True,
    )
    if data.empty:
      return {}

    close_data = None
    if isinstance(data.columns, pd.MultiIndex):
      for level in range(data.columns.nlevels):
        if 'Close' in data.columns.get_level_values(level):
          close_data = data.xs('Close', axis=1, level=level)
          break
    elif 'Close' in data.columns:
      close_data = data['Close']
    if close_data is None:
      return {}
    if isinstance(close_data, pd.Series):
      close_data = close_data.to_frame(name=tickers[0])

    prices = {}
    for ticker in tickers:
      if ticker not in close_data.columns:
        continue
      series = pd.to_numeric(close_data[ticker], errors='coerce').dropna()
      if not series.empty and float(series.iloc[-1]) > 0:
        prices[ticker] = float(series.iloc[-1])
    return prices
  except Exception as e:
    raise RuntimeError(f'미국 장중 시세 수집 중 오류 발생: {e}') from e


def fetch_us_intraday_prices(tickers, force_refresh=False):
  normalized_tickers = tuple(sorted(set(ticker for ticker in tickers if ticker)))
  if force_refresh:
    _fetch_us_intraday_prices.clear()
  return _fetch_us_intraday_prices(normalized_tickers)


def overlay_market_prices(price_index, live_prices, target_date):
  quote_date = np.datetime64(pd.Timestamp(target_date).normalize(), 'ns')
  for ticker, price in live_prices.items():
    ticker_data = price_index.get(ticker)
    if ticker_data is None:
      price_index[ticker] = {
          'dates': np.array([quote_date], dtype='datetime64[ns]'),
          'values': np.array([price], dtype=float),
      }
      continue

    dates = ticker_data['dates']
    values = ticker_data['values']
    position = np.searchsorted(dates, quote_date)
    if position < len(dates) and dates[position] == quote_date:
      values = values.copy()
      values[position] = price
    elif position == len(dates):
      dates = np.append(dates, quote_date)
      values = np.append(values, price)
    else:
      continue
    price_index[ticker] = {'dates': dates, 'values': values}


# -----------------------------------------------------------------------------
# 3. Plotly 레이아웃 및 범주 헬퍼 함수
# -----------------------------------------------------------------------------
def build_legend_config(mode_str):
  """모바일 가독성 향상 레이아웃 설정"""
  if mode_str == '우측 배치':
    return (
        dict(
            orientation='v',
            yanchor='top',
            y=1.0,
            xanchor='left',
            x=1.02,
            font=dict(size=10),
        ),
        True,
        dict(t=120, b=50, l=10, r=140),
    )
  elif mode_str == '하단 배치':
    return (
        dict(
            orientation='h',
            yanchor='top',
            y=-0.35,
            xanchor='left',
            x=0,
            entrywidthmode='pixels',
            entrywidth=100,
            font=dict(size=10),
        ),
        True,
        dict(t=120, b=140, l=10, r=20),
    )
  else:  # '숨김'
    return dict(), False, dict(t=120, b=50, l=10, r=20)


def trim_item_history_after_last_holding(df):
  if df.empty:
    return df.copy()

  quantity_column = (
      '_holding_quantity'
      if '_holding_quantity' in df.columns
      else '총평가금액'
  )
  dated_df = df.copy()
  dated_df['_item_date'] = pd.to_datetime(
      dated_df['Date'], errors='coerce'
  )
  held_rows = dated_df[
      pd.to_numeric(
          dated_df[quantity_column], errors='coerce'
      ).fillna(0) > 0
  ]
  last_held_dates = (
      held_rows.groupby(
          ['account_num', 'item_name'], dropna=False
      )['_item_date']
      .max()
      .rename('_last_held_date')
      .reset_index()
  )
  if last_held_dates.empty:
    return df.iloc[0:0].copy()

  dated_df = dated_df.merge(
      last_held_dates,
      on=['account_num', 'item_name'],
      how='inner',
  )
  return dated_df[
      dated_df['_item_date'] <= dated_df['_last_held_date']
  ].drop(columns=['_item_date', '_last_held_date'])


def order_groups_by_current_value(latest_df, group_column, all_groups):
  quantity_column = (
      '_holding_quantity'
      if '_holding_quantity' in latest_df.columns
      else '총평가금액'
  )
  current_quantities = latest_df.groupby(group_column)[
      quantity_column
  ].sum(min_count=1).fillna(0)
  current_item_groups = set(
      current_quantities[current_quantities > 0].index
  )
  current_values = latest_df.groupby(group_column)[
      '총평가금액'
  ].sum(min_count=1).fillna(0)
  available_groups = set(all_groups)
  active_groups = sorted(
      (
          group for group in current_item_groups
          if group in available_groups
      ),
      key=lambda group: (
          -float(current_values.get(group, 0)),
          str(group),
      ),
  )
  inactive_groups = sorted(
      (
          group for group in all_groups
          if group not in current_item_groups
      ),
      key=str,
  )
  return active_groups + inactive_groups, current_item_groups


def format_holding_group_label(group, group_column, current_groups):
  if group_column != 'item_name':
    return str(group)
  status = '현재 보유' if group in current_groups else '미보유'
  return f'[{status}] {group}'


TREND_FREQUENCY_OPTIONS = [
    '일간 (매일)',
    '일간 (주말 제외)',
    '주간 (매주 토요일)',
    '월간 (매달 말일)',
    '연간 (매년 말일)',
]


def set_all_chart_display_frequencies(frequency):
  if frequency not in TREND_FREQUENCY_OPTIONS:
    raise ValueError(f'지원하지 않는 차트 표시 주기입니다: {frequency}')
  for state_key in list(st.session_state.keys()):
    if state_key.endswith('_display_frequency'):
      st.session_state[state_key] = frequency


def sync_global_chart_frequency_from_query():
  frequency = st.session_state['trend_freq_str']
  st.session_state['trend_global_display_frequency'] = frequency


def apply_query_chart_frequency():
  frequency = st.session_state['trend_freq_str']
  st.session_state['trend_global_display_frequency'] = frequency
  set_all_chart_display_frequencies(frequency)


def apply_global_chart_frequency():
  frequency = st.session_state['trend_global_display_frequency']
  st.session_state['trend_freq_str'] = frequency
  set_all_chart_display_frequencies(frequency)


def render_resizable_plotly_chart(
    fig, key, on_select=None, selection_mode=None,
    display_frequency_key=None,
):
  frequency = None
  if (
      st.session_state.get('trend_calc_is_daily', False)
      and get_plotly_date_range(fig) is not None
  ):
    default_frequency = st.session_state.get(
        'trend_freq_str', '일간 (주말 제외)'
    )
    if default_frequency not in TREND_FREQUENCY_OPTIONS:
      default_frequency = '일간 (주말 제외)'
    frequency = st.selectbox(
        '차트 표시 주기',
        options=TREND_FREQUENCY_OPTIONS,
        index=TREND_FREQUENCY_OPTIONS.index(default_frequency),
        key=display_frequency_key or f'{key}_display_frequency',
        help=(
            '이 차트의 표시 주기만 바꿉니다. 데이터 점에 마우스를 '
            '올리면 해당 그룹의 보유종목별 손익 또는 수익률을 봅니다.'
        ),
    )
    if frequency != '일간 (매일)':
      query_start = st.session_state.get('trend_start_date')
      query_end = st.session_state.get('trend_end_date')
      if query_start is None or query_end is None:
        query_start, query_end = get_plotly_date_range(fig)
      fig = resample_plotly_figure(
          fig, frequency, query_start, query_end
      )

  has_item_details = (
      frequency is not None
      and any(
          isinstance(trace.meta, dict)
          and 'item_detail_group_col' in trace.meta
          for trace in fig.data
      )
  )
  if has_item_details:
    add_item_details_to_hover(fig, frequency)
  chart_options = {
      'use_container_width': True,
      'key': key,
      'config': {
          'responsive': True,
          'displayModeBar': True,
          'displaylogo': False,
      },
  }
  if not has_item_details and on_select is not None:
    chart_options['on_select'] = on_select
  if not has_item_details and selection_mode is not None:
    chart_options['selection_mode'] = selection_mode
  chart_event = st.plotly_chart(fig, **chart_options)
  return chart_event


def get_trend_display_dates(start_date, end_date, frequency):
  date_range = pd.date_range(start=start_date, end=end_date)
  if frequency == '일간 (주말 제외)':
    display_dates = date_range[date_range.dayofweek < 5]
  elif frequency == '주간 (매주 토요일)':
    display_dates = date_range[date_range.dayofweek == 5]
  elif frequency == '월간 (매달 말일)':
    display_dates = date_range[date_range.is_month_end]
  elif frequency == '연간 (매년 말일)':
    display_dates = date_range[date_range.is_year_end]
  else:
    display_dates = date_range
  return pd.DatetimeIndex(
      sorted(set(display_dates).union({pd.Timestamp(end_date)}))
  )


def get_plotly_date_range(fig):
  for trace in fig.data:
    if trace.x is None:
      continue
    values = list(trace.x)
    if not values or not all(
        isinstance(value, (pd.Timestamp, datetime, date, np.datetime64))
        or (
            isinstance(value, str)
            and re.match(
                r'^\d{4}[-/]\d{1,2}[-/]\d{1,2}', value.strip()
            )
        )
        for value in values
    ):
      continue
    parsed_dates = pd.to_datetime(values, errors='coerce')
    if parsed_dates.notna().all():
      parsed_dates = pd.DatetimeIndex(parsed_dates).normalize()
      return parsed_dates.min().date(), parsed_dates.max().date()
  return None


def resample_plotly_figure(fig, frequency, start_date, end_date):
  figure = go.Figure(fig)
  display_dates = get_trend_display_dates(
      start_date, end_date, frequency
  )
  display_labels = display_dates.strftime('%Y-%m-%d').tolist()
  display_date_set = set(display_labels)
  title = (
      figure.layout.title.text
      if figure.layout.title and figure.layout.title.text else ''
  )

  def get_aggregation_kind(trace):
    trace_name = trace.name or ''
    context = f'{title} {trace_name}'
    if '주기별 수익률' in context:
      return 'compound'
    if '주기별 평가손익' in context:
      return 'sum'
    return 'last'

  def compound_return(values):
    numeric_values = pd.to_numeric(values, errors='coerce').dropna()
    if numeric_values.empty:
      return np.nan
    return ((1 + numeric_values / 100).prod() - 1) * 100

  for trace in figure.data:
    if trace.x is None or trace.y is None:
      continue
    x_values = list(trace.x)
    y_values = list(trace.y)
    if len(x_values) != len(y_values) or not x_values:
      continue
    if not all(
        isinstance(value, (pd.Timestamp, datetime, date, np.datetime64))
        or (
            isinstance(value, str)
            and re.match(
                r'^\d{4}[-/]\d{1,2}[-/]\d{1,2}', value.strip()
            )
        )
        for value in x_values
    ):
      continue

    parsed_dates = pd.DatetimeIndex(
        pd.to_datetime(x_values, errors='coerce')
    ).normalize()
    valid_rows = ~parsed_dates.isna()
    if not valid_rows.any():
      continue
    target_positions = np.zeros(len(parsed_dates), dtype=int)
    target_positions[valid_rows] = display_dates.searchsorted(
        parsed_dates[valid_rows], side='left'
    )
    valid_rows &= target_positions < len(display_dates)
    period_labels = np.full(len(parsed_dates), None, dtype=object)
    period_labels[valid_rows] = display_dates.take(
        target_positions[valid_rows]
    ).strftime('%Y-%m-%d')
    numeric_values = pd.to_numeric(
        pd.Series(y_values), errors='coerce'
    ).to_numpy()
    trace_data = pd.DataFrame({
        'period': period_labels,
        'value': numeric_values,
    })
    trace_data = trace_data[
        trace_data['period'].isin(display_date_set)
    ]
    kind = get_aggregation_kind(trace)
    if kind == 'sum':
      aggregated = trace_data.groupby('period')['value'].sum(min_count=1)
    elif kind == 'compound':
      aggregated = (
          trace_data.groupby('period')['value'].agg(compound_return)
      )
    else:
      aggregated = trace_data.groupby('period')['value'].last()
    trace.x = display_labels
    trace.y = aggregated.reindex(display_labels).tolist()

    for array_name in ('text', 'hovertext', 'customdata'):
      point_values = getattr(trace, array_name, None)
      if point_values is None or isinstance(point_values, str):
        continue
      point_values = list(point_values)
      if len(point_values) != len(period_labels):
        continue
      sampled_values = {}
      for label, value in zip(period_labels, point_values):
        if label is not None:
          sampled_values[label] = value
      setattr(
          trace,
          array_name,
          [sampled_values.get(label) for label in display_labels],
      )

  figure.update_xaxes(
      categoryorder='array', categoryarray=display_labels
  )
  return figure


def create_item_detail_meta(group_col, group_value, metric, use_ex_fx=False):
  if group_col not in {
      'whose', 'account_num', 'account_type', 'category2', 'category4'
  }:
    return None
  return {
      'item_detail_group_col': group_col,
      'item_detail_group_value': str(group_value),
      'item_detail_metric': metric,
      'item_detail_use_ex_fx': bool(use_ex_fx),
  }


def show_item_details_for_chart_point(fig, chart_event, frequency):
  if chart_event is None:
    return
  selection = getattr(chart_event, 'selection', None)
  points = getattr(selection, 'points', [])
  if not points:
    return

  raw_df = st.session_state.get('trend_calc_df')
  if not isinstance(raw_df, pd.DataFrame) or raw_df.empty:
    return

  for point in reversed(points):
    try:
      curve_number = int(point.get('curve_number'))
    except (TypeError, ValueError):
      continue
    if not 0 <= curve_number < len(fig.data):
      continue
    trace = fig.data[curve_number]
    metadata = trace.meta
    if not isinstance(metadata, dict):
      continue

    selected_date_value = point.get('x')
    if selected_date_value is None:
      try:
        point_index = int(
            point.get('point_index', point.get('point_number'))
        )
      except (TypeError, ValueError):
        continue
      trace_dates = list(trace.x) if trace.x is not None else []
      if not 0 <= point_index < len(trace_dates):
        continue
      selected_date_value = trace_dates[point_index]
    try:
      selected_date = pd.Timestamp(selected_date_value).normalize()
    except (TypeError, ValueError):
      continue

    group_col = metadata['item_detail_group_col']
    if group_col not in raw_df.columns:
      continue
    group_value = metadata['item_detail_group_value']
    group_rows = raw_df[
        raw_df[group_col].astype(str) == group_value
    ].copy()
    if group_rows.empty:
      continue

    start_date = st.session_state.get('trend_start_date')
    end_date = st.session_state.get('trend_end_date')
    if start_date is None or end_date is None:
      date_range = get_plotly_date_range(fig)
      if date_range is None:
        continue
      start_date, end_date = date_range
    start_timestamp = pd.Timestamp(start_date).normalize()
    end_timestamp = pd.Timestamp(end_date).normalize()
    display_dates = get_trend_display_dates(
        start_timestamp, end_timestamp, frequency
    )
    display_index = display_dates.get_indexer([selected_date])[0]
    if display_index < 0:
      display_index = int(
          display_dates.searchsorted(selected_date, side='left')
      )
      display_index = min(display_index, len(display_dates) - 1)
      selected_date = display_dates[display_index]
    period_start = (
        display_dates[display_index - 1]
        if display_index > 0
        else start_timestamp - pd.Timedelta(days=1)
    )

    group_rows['_detail_date'] = pd.to_datetime(
        group_rows['Date'], errors='coerce'
    ).dt.normalize()
    group_rows['총평가금액'] = pd.to_numeric(
        group_rows['총평가금액'], errors='coerce'
    )
    if metadata.get('item_detail_use_ex_fx', False):
      period_profit_column = (
          '주기별 평가손익_ex_fx'
          if '주기별 평가손익_ex_fx' in group_rows.columns
          else '주기별 평가손익'
      )
      group_rows['_detail_period_profit'] = pd.to_numeric(
          group_rows[period_profit_column], errors='coerce'
      )
      if (
          'whose' in group_rows.columns
          and '주기별 평가손익_bj_ex_fx' in group_rows.columns
      ):
        bj_rows = group_rows['whose'] == 'BJ'
        group_rows.loc[bj_rows, '_detail_period_profit'] = pd.to_numeric(
            group_rows.loc[bj_rows, '주기별 평가손익_bj_ex_fx'],
            errors='coerce',
        )
    else:
      group_rows['_detail_period_profit'] = pd.to_numeric(
          group_rows['주기별 평가손익'], errors='coerce'
      )
    group_rows['_detail_return'] = pd.to_numeric(
        group_rows['주기별 수익률'], errors='coerce'
    )
    group_rows = group_rows[
        ~group_rows['item_name'].astype(str).str.contains('현금', na=False)
    ].dropna(subset=['_detail_date', 'item_name'])

    snapshot_dates = group_rows.loc[
        (group_rows['_detail_date'] > period_start)
        & (group_rows['_detail_date'] <= selected_date),
        '_detail_date',
    ]
    if snapshot_dates.empty:
      continue
    snapshot_date = snapshot_dates.max()
    end_rows = group_rows[group_rows['_detail_date'] == snapshot_date]
    active_items = (
        end_rows.loc[end_rows['총평가금액'] > 0, 'item_name']
        .dropna()
        .astype(str)
        .unique()
        .tolist()
    )
    if not active_items:
      st.info(
          f'[{group_value}] {selected_date:%Y-%m-%d} 기준 보유종목이 없습니다.'
      )
      return

    item_daily = (
        group_rows[group_rows['item_name'].astype(str).isin(active_items)]
        .groupby(['_detail_date', 'item_name'], dropna=False)
        .agg({
            '_detail_period_profit': lambda values: values.sum(min_count=1),
            '_detail_return': 'mean',
        })
        .reset_index()
    )
    period_rows = item_daily[
        (item_daily['_detail_date'] > period_start)
        & (item_daily['_detail_date'] <= selected_date)
    ]
    cumulative_rows = item_daily[
        (item_daily['_detail_date'] >= start_timestamp)
        & (item_daily['_detail_date'] <= selected_date)
    ]

    def compound_item_return(values):
      returns = pd.to_numeric(values, errors='coerce').dropna()
      if returns.empty:
        return np.nan
      return ((1 + returns / 100).prod() - 1) * 100

    metric = metadata['item_detail_metric']
    metric_labels = {
        'period_profit': '기간 평가손익',
        'cumulative_profit': '조회 구간 누적 평가손익',
        'period_return': '기간 수익률',
        'cumulative_return': '조회 구간 누적 수익률',
    }
    if metric not in metric_labels:
      continue

    detail_rows = []
    for item_name in active_items:
      item_period = period_rows[
          period_rows['item_name'].astype(str) == item_name
      ]
      item_cumulative = cumulative_rows[
          cumulative_rows['item_name'].astype(str) == item_name
      ]
      if metric == 'period_profit':
        value = item_period['_detail_period_profit'].sum(min_count=1)
      elif metric == 'cumulative_profit':
        value = item_cumulative['_detail_period_profit'].sum(min_count=1)
      elif metric == 'period_return':
        value = compound_item_return(item_period['_detail_return'])
      else:
        value = compound_item_return(item_cumulative['_detail_return'])
      if pd.isna(value):
        continue
      formatted_value = (
          f'{value:,.0f}원'
          if metric in ('period_profit', 'cumulative_profit')
          else f'{value:.2f}%'
      )
      detail_rows.append({
          '보유종목': item_name,
          metric_labels[metric]: formatted_value,
          '_sort_value': abs(value),
      })

    if not detail_rows:
      st.info('선택한 차트 지표에 표시할 보유종목 데이터가 없습니다.')
      return
    detail_df = (
        pd.DataFrame(detail_rows)
        .sort_values('_sort_value', ascending=False)
        .drop(columns='_sort_value')
        .reset_index(drop=True)
    )
    fx_suffix = (
        ' (환차손 제외)'
        if metadata.get('item_detail_use_ex_fx', False) else ''
    )
    st.markdown(
        f"##### [{group_value}] {selected_date:%Y-%m-%d} "
        f"{metric_labels[metric]}{fx_suffix} · 보유종목별"
    )
    st.dataframe(
        detail_df,
        use_container_width=True,
        hide_index=True,
        height=320,
    )
    return


def add_item_details_to_hover(fig, frequency):
  raw_df = st.session_state.get('trend_calc_df')
  if not isinstance(raw_df, pd.DataFrame) or raw_df.empty:
    return

  start_date = st.session_state.get('trend_start_date')
  end_date = st.session_state.get('trend_end_date')
  if start_date is None or end_date is None:
    date_range = get_plotly_date_range(fig)
    if date_range is None:
      return
    start_date, end_date = date_range
  start_timestamp = pd.Timestamp(start_date).normalize()
  end_timestamp = pd.Timestamp(end_date).normalize()
  display_dates = get_trend_display_dates(
      start_timestamp, end_timestamp, frequency
  )

  cache_context = (
      id(raw_df),
      start_timestamp.isoformat(),
      end_timestamp.isoformat(),
      frequency,
  )
  cached = st.session_state.get('_trend_item_detail_hover_cache')
  if not isinstance(cached, dict) or cached.get('context') != cache_context:
    cached = {'context': cache_context, 'values': {}}
    st.session_state['_trend_item_detail_hover_cache'] = cached

  for trace in fig.data:
    metadata = trace.meta
    if not isinstance(metadata, dict):
      continue
    group_col = metadata['item_detail_group_col']
    group_value = metadata['item_detail_group_value']
    metric = metadata['item_detail_metric']
    use_ex_fx = metadata.get('item_detail_use_ex_fx', False)
    metric_label = (
        '수익률'
        if metric in ('period_return', 'cumulative_return')
        else '평가손익'
    )
    cache_key = (group_col, group_value, metric, bool(use_ex_fx))
    hover_by_date = cached['values'].get(cache_key)
    if hover_by_date is None:
      required_columns = {
          group_col,
          'Date',
          'item_name',
          '총평가금액',
          '주기별 평가손익',
          '주기별 수익률',
      }
      if not required_columns.issubset(raw_df.columns):
        continue

      group_rows = raw_df.loc[
          raw_df[group_col].astype(str) == group_value,
          list(required_columns),
      ].copy()
      if group_rows.empty:
        continue
      group_rows['_detail_date'] = pd.to_datetime(
          group_rows['Date'], errors='coerce'
      ).dt.normalize()
      group_rows['_detail_eval'] = pd.to_numeric(
          group_rows['총평가금액'], errors='coerce'
      )
      if use_ex_fx:
        period_profit_column = (
            '주기별 평가손익_ex_fx'
            if '주기별 평가손익_ex_fx' in raw_df.columns
            else '주기별 평가손익'
        )
        group_rows['_detail_period_profit'] = pd.to_numeric(
            raw_df.loc[group_rows.index, period_profit_column],
            errors='coerce',
        )
        if (
            'whose' in raw_df.columns
            and '주기별 평가손익_bj_ex_fx' in raw_df.columns
        ):
          bj_rows = raw_df.loc[group_rows.index, 'whose'] == 'BJ'
          group_rows.loc[bj_rows, '_detail_period_profit'] = pd.to_numeric(
              raw_df.loc[
                  group_rows.index[bj_rows],
                  '주기별 평가손익_bj_ex_fx',
              ],
              errors='coerce',
          )
      else:
        group_rows['_detail_period_profit'] = pd.to_numeric(
            raw_df.loc[group_rows.index, '주기별 평가손익'],
            errors='coerce',
        )
      group_rows['_detail_return'] = pd.to_numeric(
          raw_df.loc[group_rows.index, '주기별 수익률'],
          errors='coerce',
      )
      group_rows = group_rows[
          group_rows['_detail_date'].between(
              start_timestamp, end_timestamp
          )
          & group_rows['item_name'].notna()
          & ~group_rows['item_name'].astype(str).str.contains(
              '현금', na=False
          )
      ].copy()
      if group_rows.empty:
        continue
      group_rows['_detail_item'] = group_rows['item_name'].astype(str)
      period_indices = display_dates.searchsorted(
          pd.DatetimeIndex(group_rows['_detail_date']), side='left'
      )
      valid_periods = period_indices < len(display_dates)
      group_rows = group_rows.loc[valid_periods].copy()
      if group_rows.empty:
        continue
      group_rows['_period_index'] = period_indices[valid_periods]

      daily_grouped = group_rows.groupby(
          ['_detail_date', '_period_index', '_detail_item'],
          dropna=False,
      )
      daily_items = daily_grouped.agg(
          _detail_eval=('_detail_eval', 'sum'),
          _detail_return=('_detail_return', 'mean'),
      ).join(
          daily_grouped['_detail_period_profit']
          .sum(min_count=1)
          .rename('_detail_period_profit')
      ).reset_index()
      last_period_dates = daily_items.groupby(
          '_period_index'
      )['_detail_date'].transform('max')
      active_items = daily_items[
          (daily_items['_detail_date'] == last_period_dates)
          & (daily_items['_detail_eval'] > 0)
      ]
      active_by_period = (
          active_items.groupby('_period_index')['_detail_item']
          .apply(list)
          .to_dict()
      )

      daily_items['_return_factor'] = (
          1 + daily_items['_detail_return'] / 100
      )
      period_grouped = daily_items.groupby(
          ['_period_index', '_detail_item'], dropna=False
      )
      period_items = pd.DataFrame({
          '_detail_period_profit': (
              period_grouped['_detail_period_profit'].sum(min_count=1)
          ),
          '_return_factor': period_grouped['_return_factor'].prod(
              min_count=1
          ),
      }).reset_index()
      period_items['_detail_return'] = (
          period_items['_return_factor'] - 1
      ) * 100
      period_items = period_items.sort_values(
          ['_detail_item', '_period_index']
      )
      period_items['_cumulative_profit'] = (
          period_items.groupby('_detail_item')[
              '_detail_period_profit'
          ].cumsum()
      )
      period_items['_cumulative_return'] = (
          (period_items.groupby('_detail_item')['_return_factor'].cumprod()
           - 1)
          * 100
      )
      metric_column = {
          'period_profit': '_detail_period_profit',
          'period_return': '_detail_return',
          'cumulative_profit': '_cumulative_profit',
          'cumulative_return': '_cumulative_return',
      }.get(metric)
      if metric_column is None:
        continue
      value_by_period_item = period_items.set_index(
          ['_period_index', '_detail_item']
      )[metric_column].to_dict()

      hover_by_date = {}
      for period_index, display_date in enumerate(display_dates):
        detail_rows = []
        for item_name in active_by_period.get(period_index, []):
          value = value_by_period_item.get((period_index, item_name))
          if pd.isna(value):
            continue
          detail_rows.append((item_name, float(value)))
        detail_rows.sort(key=lambda row: abs(row[1]), reverse=True)
        lines = [
            f'{html.escape(item_name)}: '
            f'{value:,.0f}원' if metric_label == '평가손익'
            else f'{html.escape(item_name)}: {value:.2f}%'
            for item_name, value in detail_rows[:10]
        ]
        if len(detail_rows) > 10:
          lines.append(f'외 {len(detail_rows) - 10}종')
        hover_by_date[display_date.strftime('%Y-%m-%d')] = (
            '<br>'.join(lines) if lines else '보유 종목별 지표 없음'
        )
      cached['values'][cache_key] = hover_by_date

    point_dates = pd.to_datetime(
        list(trace.x) if trace.x is not None else [],
        errors='coerce',
    )
    trace.customdata = [
        hover_by_date.get(
            pd.Timestamp(point_date).strftime('%Y-%m-%d'),
            '보유 종목별 지표 없음',
        )
        if pd.notna(point_date) else '보유 종목별 지표 없음'
        for point_date in point_dates
    ]
    value_format = (
        '%{y:.2f}%'
        if metric in ('period_return', 'cumulative_return')
        else '%{y:,.0f}원'
    )
    trace.hovertemplate = (
        f'%{{x}}<br>{value_format}<br>'
        f'<b>보유 종목별 {metric_label} (절댓값 상위 10)</b><br>'
        '%{customdata}'
        f'<extra>{html.escape(str(trace.name or ""))}</extra>'
    )


def save_daily_eval_item_color(item_name, color_widget_key):
  item_colors = st.session_state.get(
      'daily_eval_shared_item_colors', {}
  ).copy()
  item_colors[item_name] = st.session_state[color_widget_key]
  st.session_state['daily_eval_shared_item_colors'] = item_colors


def get_summary_periods(as_of_date, market_sessions):
  as_of = pd.Timestamp(as_of_date).normalize()
  year_start = pd.Timestamp(as_of.year, 1, 1)
  current_week_start = as_of - pd.Timedelta(days=as_of.weekday())
  sessions = pd.DatetimeIndex(
      pd.to_datetime(market_sessions)
  ).normalize().unique().sort_values()
  completed_sessions = sessions[sessions < as_of]
  if len(completed_sessions):
    last_trading_day = completed_sessions[-1]
  else:
    last_trading_day = as_of - pd.offsets.BDay(1)

  return [
      ('일간', last_trading_day + pd.Timedelta(days=1), as_of),
      ('주간', current_week_start, as_of),
      ('월간', pd.Timestamp(as_of.year, as_of.month, 1), as_of),
      ('연간', year_start, as_of),
  ]


def get_summary_calculation_dates(
    start_date, end_date, portfolio_dates, market_sessions
):
  """Limit summary valuation points to holding changes, baselines, and the end date."""
  start = pd.Timestamp(start_date).normalize()
  end = pd.Timestamp(end_date).normalize()
  dates = {end}
  if start <= end:
    dates.add(start)
    portfolio_dates = pd.to_datetime(
        pd.Series(portfolio_dates), errors='coerce'
    ).dropna()
    for value in portfolio_dates:
      holding_change = pd.Timestamp(value).normalize()
      if start <= holding_change <= end:
        dates.add(holding_change)
        previous_day = holding_change - pd.Timedelta(days=1)
        if start <= previous_day <= end:
          dates.add(previous_day)
    dates.update(
        period_start - pd.Timedelta(days=1)
        for _, period_start, _ in get_summary_periods(end, market_sessions)
        if start <= period_start - pd.Timedelta(days=1) <= end
    )
  return pd.DatetimeIndex(sorted(dates))


def calculate_combined_cumulative_return(
    metrics, profit_column='주기별 평가손익', base_column='합산기준액',
    start_date=None, exclude_start_date_group=None,
):
  if metrics.empty or not {profit_column, base_column, 'Date'}.issubset(
      metrics.columns
  ):
    return np.nan
  if start_date is not None:
    metric_dates = pd.to_datetime(metrics['Date'], errors='coerce')
    selected_dates = metric_dates >= pd.Timestamp(start_date)
    if (
        exclude_start_date_group is not None
        and exclude_start_date_group[0] in metrics.columns
    ):
      group_column, group_value = exclude_start_date_group
      selected_dates &= ~(
          (metric_dates == pd.Timestamp(start_date))
          & (metrics[group_column] == group_value)
      )
    metrics = metrics.loc[selected_dates]
  valid = metrics[
      profit_column
  ].notna() & metrics[base_column].notna() & (metrics[base_column] > 0)
  periods = (
      metrics.loc[valid]
      .groupby('Date')[[profit_column, base_column]]
      .sum()
      .sort_index()
  )
  if periods.empty:
    return np.nan
  growth_factors = 1 + periods[profit_column] / periods[base_column]
  return (growth_factors.prod() - 1) * 100


def get_history_evaluation_values(
    history_df, use_ex_fx=False, use_bj_fixed_fx=False
):
  if history_df.empty:
    return history_df.assign(_history_eval=pd.Series(dtype=float))
  result = history_df.copy()
  value_column = '총평가금액_ex_fx' if use_ex_fx else '총평가금액'
  result['_history_eval'] = result[value_column]
  if (
      use_ex_fx
      and use_bj_fixed_fx
      and '총평가금액_bj_ex_fx' in result.columns
  ):
    bj_mask = result['whose'] == 'BJ'
    result.loc[bj_mask, '_history_eval'] = result.loc[
        bj_mask, '총평가금액_bj_ex_fx'
    ]
  return result


def calculate_drawdown(current_value, peak_value):
  if (
      pd.isna(current_value)
      or pd.isna(peak_value)
      or peak_value <= 0
  ):
    return np.nan, np.nan
  amount = current_value - peak_value
  return amount, amount / peak_value * 100


def calculate_price_drawdown_rate(prices):
  valid_prices = pd.to_numeric(prices, errors='coerce').dropna()
  if valid_prices.empty:
    return np.nan
  return calculate_drawdown(
      float(valid_prices.iloc[-1]), float(valid_prices.max())
  )[1]


def style_trend_report_table(table):
  numeric_columns = table.select_dtypes(include='number').columns
  column_config = {}
  scale_groups = {}
  group_max_abs = {}
  wrapped_labels = {
      '선택구간 누적 평가 손익 (원)': '구간손익\n(원)',
      '최종 기말 평가 금액 (원)': '평가액\n(원)',
      '점유율 (%)': '비중\n(%)',
      '선택구간 누적 수익률 (%)': '구간수익률\n(%)',
      '고점 대비 하락 금액 (원)': '고점대비 하락액\n(원)',
      '고점 대비 하락률 (%)': '고점대비 하락률\n(%)',
      '연간 수익 (원)': '연간 수익\n(원)',
      '연간 수익* (원)': '연간 수익*\n(원)',
      '연간 수익률 (%)': '연간 수익률\n(%)',
      '연간 수익률* (%)': '연간 수익률*\n(%)',
  }
  for column in table.columns:
    if column not in numeric_columns:
      column_config[column] = st.column_config.TextColumn(
          label=wrapped_labels.get(str(column), str(column)),
          width='small',
      )
  for column in numeric_columns:
    values = pd.to_numeric(table[column], errors='coerce')
    column_name = str(column)
    if '점유율' in column_name:
      scale_group = 'share'
    elif '수익률' in column_name or '하락률' in column_name:
      scale_group = 'return'
    elif '손익' in column_name or '하락 금액' in column_name:
      scale_group = 'profit'
    elif '평가금액' in column_name or '평가 금액' in column_name:
      scale_group = 'evaluation'
    else:
      scale_group = ('column', column)
    scale_groups[column] = scale_group
    max_abs = values.abs().max()
    if pd.notna(max_abs):
      group_max_abs[scale_group] = max(
          group_max_abs.get(scale_group, 0.0),
          float(max_abs),
      )

  styled_table = table.style

  def blend_with_white(hex_color, strength):
    red, green, blue = (
        int(hex_color[index:index + 2], 16)
        for index in (1, 3, 5)
    )
    red = round(255 + (red - 255) * strength)
    green = round(255 + (green - 255) * strength)
    blue = round(255 + (blue - 255) * strength)
    return f'#{red:02x}{green:02x}{blue:02x}'

  def color_value(value, scale_limit, scale_group):
    number = pd.to_numeric(value, errors='coerce')
    if pd.isna(number):
      return ''
    if scale_limit <= 0 or number == 0:
      return ''
    intensity = min(abs(number) / scale_limit, 1.0)
    if scale_group == 'return' or scale_group == 'profit':
      base_color = '#b42318' if number < 0 else '#137333'
    else:
      base_color = '#2563a6'
    strength = 0.12 + intensity * 0.48
    background_color = blend_with_white(base_color, strength)
    return f'background-color: {background_color};'

  for column in numeric_columns:
    column_name = str(column)
    scale_group = scale_groups[column]
    scale_limit = group_max_abs.get(scale_group, 0.0)
    styled_table = styled_table.apply(
        lambda cells, limit=scale_limit, group=scale_group: [
            color_value(value, limit, group) for value in cells
        ],
        subset=[column],
    )
    if '%' in column_name or '수익률' in column_name or '점유율' in column_name:
      number_format = '%.2f%%'
    elif '원' in column_name or '손익' in column_name or '금액' in column_name:
      number_format = '%,.0f'
    else:
      number_format = 'localized'
    column_config[column] = st.column_config.NumberColumn(
        label=wrapped_labels.get(column_name, column_name),
        width='small',
        format=number_format,
    )
  return styled_table, column_config


def render_summary_page(
    calc_df,
    history_eval_df,
    benchmark_data,
    as_of_date,
    market_sessions,
):
  period_windows = get_summary_periods(as_of_date, market_sessions)
  summary_data = calc_df.copy()
  summary_data['Date'] = pd.to_datetime(summary_data['Date']).dt.normalize()
  summary_data['whose'] = summary_data['whose'].fillna('미지정').astype(str)
  summary_data['account_type'] = summary_data['account_type'].fillna(
      '미지정'
  ).astype(str)
  summary_data['account_num'] = summary_data['account_num'].fillna(
      '미지정'
  ).astype(str)
  summary_data['category4'] = summary_data['category4'].fillna(
      '미지정'
  ).astype(str)
  summary_data['item_name'] = summary_data['item_name'].fillna(
      '미지정'
  ).astype(str)

  def numeric_column(frame, column):
    if column not in frame.columns:
      return pd.Series(np.nan, index=frame.index, dtype=float)
    return pd.to_numeric(frame[column], errors='coerce')

  st.header('📊 SUMMARY | 기간별 자산·지수 비교')
  st.caption(
      '표의 체크박스로 WHOSE 또는 지수를 선택하면 하위 내용을 확인할 수 있습니다. '
      '일간·주간·월간은 직전 완료 구간, 연간은 전년도 말 기준 YTD입니다. '
      '지수는 수익률 기준 참조값이며 가격 수익률만 표시하고 배당·환율은 제외합니다. '
      '수익률·손익은 0 기준으로 양수는 녹색, 음수는 적색으로 표시하고, '
      '평가금액·점유율은 파란색으로 표시합니다. 색의 농도는 표 안의 같은 지표 단위 '
      '공통 기준이며, 숫자값 기준 정렬이 가능합니다. '
      '역대 고점대비 하락은 전체 합산·WHOSE·계좌·계좌유형 표에만 표시합니다. '
      '저장된 기간의 최고 일별 평가액과 현재 평가액을 입출금 보정 없이 비교합니다. '
      '현금성 자산의 수익률·평가손익은 표시하지 않습니다.'
  )
  use_ex_fx = st.toggle(
      '🔀 환차손 제외 결과로 보기',
      key='summary_ex_fx',
      help='USD 보유자산을 고정 환율 기준으로 평가합니다.',
  )

  regular_eval = numeric_column(summary_data, '총평가금액')
  ex_fx_eval = numeric_column(summary_data, '총평가금액_ex_fx')
  bj_ex_fx_eval = numeric_column(summary_data, '총평가금액_bj_ex_fx')
  regular_profit = numeric_column(summary_data, '주기별 평가손익')
  ex_fx_profit = numeric_column(summary_data, '주기별 평가손익_ex_fx')
  bj_ex_fx_profit = numeric_column(summary_data, '주기별 평가손익_bj_ex_fx')
  if use_ex_fx:
    summary_data['_summary_eval'] = ex_fx_eval.where(
        summary_data['whose'] != 'BJ', bj_ex_fx_eval
    )
    summary_data['_summary_profit'] = ex_fx_profit.where(
        summary_data['whose'] != 'BJ', bj_ex_fx_profit
    )
  else:
    summary_data['_summary_eval'] = regular_eval
    summary_data['_summary_profit'] = regular_profit
  cash_asset_mask = summary_data['item_name'].str.contains('현금', na=False)
  summary_data.loc[cash_asset_mask, '_summary_profit'] = np.nan
  summary_data['_summary_eval'] = summary_data['_summary_eval'].fillna(0)

  history_data = history_eval_df.copy()
  if not history_data.empty:
    history_data['Date'] = pd.to_datetime(
        history_data['Date'], errors='coerce'
    ).dt.normalize()
    history_data['whose'] = history_data['whose'].fillna('미지정').astype(str)
    if use_ex_fx:
      history_data['_history_eval'] = numeric_column(
          history_data, '총평가금액_ex_fx'
      ).where(
          history_data['whose'] != 'BJ',
          numeric_column(history_data, '총평가금액_bj_ex_fx'),
      )
    else:
      history_data['_history_eval'] = numeric_column(
          history_data, '총평가금액'
      )
    history_data['_history_eval'] = history_data['_history_eval'].fillna(0)
    for column in (
        'account_num', 'account_type', 'category4', 'item_name'
    ):
      if column in history_data.columns:
        history_data[column] = history_data[column].fillna('미지정').astype(str)

  account_daily = (
      summary_data.groupby(
          ['Date', 'account_num'], dropna=False
      ).agg(
          _summary_eval=('_summary_eval', 'sum'),
          _summary_profit=('_summary_profit', lambda values: values.sum(min_count=1)),
          whose=('whose', 'first'),
          account_type=('account_type', 'first'),
      )
      .reset_index()
  )
  account_metric_suffix = '_ex_fx' if use_ex_fx else ''
  account_period_col = f'계좌기준_주기손익{account_metric_suffix}'
  account_ytd_profit_col = f'계좌기준_누적손익{account_metric_suffix}'
  account_ytd_base_col = f'계좌기준_누적기준액{account_metric_suffix}'
  account_metrics = summary_data.drop_duplicates(
      ['Date', 'account_num']
  )[['Date', 'account_num']].copy()
  for target_column, source_column in (
      ('_bj_period_profit', account_period_col),
      ('_bj_ytd_profit', account_ytd_profit_col),
      ('_bj_ytd_base', account_ytd_base_col),
  ):
    account_metrics[target_column] = numeric_column(
        summary_data.drop_duplicates(['Date', 'account_num']),
        source_column,
    ).to_numpy()
  account_metrics['_sh_period_profit'] = numeric_column(
      summary_data.drop_duplicates(['Date', 'account_num']),
      '계좌기준_주기손익',
  ).to_numpy()
  account_daily = account_daily.merge(
      account_metrics, on=['Date', 'account_num'], how='left'
  )
  is_bj = account_daily['whose'] == 'BJ'
  account_daily.loc[is_bj, '_summary_profit'] = account_daily.loc[
      is_bj, '_bj_period_profit'
  ].where(
      account_daily.loc[is_bj, '_bj_period_profit'].notna(),
      account_daily.loc[is_bj, '_summary_profit'],
  )
  is_sh = account_daily['whose'] != 'BJ'
  account_daily.loc[is_sh, '_summary_profit'] = account_daily.loc[
      is_sh, '_sh_period_profit'
  ].where(
      account_daily.loc[is_sh, '_sh_period_profit'].notna(),
      account_daily.loc[is_sh, '_summary_profit'],
  )

  def benchmark_return(label, start_date, end_date):
    prices = benchmark_data.get(label)
    if prices is None or prices.empty:
      return np.nan
    price_series = prices.copy()
    price_series['Date'] = pd.to_datetime(price_series['Date_str']).dt.normalize()
    price_series['Close'] = pd.to_numeric(price_series['Close'], errors='coerce')
    price_series = price_series.dropna(subset=['Close']).sort_values('Date')
    baseline_date = start_date - pd.Timedelta(days=1)
    start_prices = price_series[price_series['Date'] <= baseline_date]
    end_prices = price_series[price_series['Date'] <= end_date]
    if start_prices.empty or end_prices.empty:
      return np.nan
    start_price = float(start_prices.iloc[-1]['Close'])
    end_price = float(end_prices.iloc[-1]['Close'])
    return (end_price / start_price - 1) * 100 if start_price > 0 else np.nan

  def benchmark_drawdown_rate(label):
    prices = benchmark_data.get(label)
    if prices is None or prices.empty:
      return np.nan
    price_data = prices.copy()
    price_data['Date'] = pd.to_datetime(
        price_data['Date_str'], errors='coerce'
    ).dt.normalize()
    price_data['Close'] = pd.to_numeric(
        price_data['Close'], errors='coerce'
    )
    price_data = price_data.dropna(subset=['Date', 'Close']).sort_values('Date')
    price_data = price_data[
        price_data['Date'] <= pd.Timestamp(as_of_date).normalize()
    ]
    return calculate_price_drawdown_rate(price_data['Close'])

  layout_columns = st.selectbox(
      '표 Layout 열 수 (조회된 데이터에 적용)',
      options=[1, 2, 3],
      key='summary_layout_columns',
  )

  def build_table(group_column, source, label, include_benchmarks=False):
    if source.empty:
      return pd.DataFrame()
    data = source.copy()
    data[group_column] = data[group_column].fillna('미지정').astype(str)
    data['Date'] = pd.to_datetime(data['Date']).dt.normalize()
    as_of = pd.Timestamp(as_of_date).normalize()
    latest_date = data.loc[data['Date'] <= as_of, 'Date'].max()
    if pd.isna(latest_date):
      return pd.DataFrame()

    latest_rows = data[data['Date'] == latest_date]
    current = latest_rows.groupby(group_column, dropna=False)[
        '_summary_eval'
    ].sum()
    show_drawdown = group_column in (
        'whose', 'account_num', 'account_type', '_owner_total'
    )
    drawdown_history = history_data
    if group_column == '_owner_total':
      if 'whose' in history_data.columns:
        drawdown_history = history_data[
            history_data['whose'].isin(['BJ', 'SH'])
        ].copy()
        drawdown_history[group_column] = 'BJ+SH 전체 합산'
      else:
        drawdown_history = pd.DataFrame()
    if show_drawdown and (
        not drawdown_history.empty
        and group_column in drawdown_history.columns
        and 'Date' in drawdown_history.columns
        and '_history_eval' in drawdown_history.columns
    ):
      history_by_date = (
          drawdown_history.groupby(
              [group_column, 'Date'], dropna=False
          )['_history_eval']
          .sum()
          .reset_index()
      )
      peak_by_group = history_by_date.groupby(
          group_column, dropna=False
      )['_history_eval'].max()
    else:
      peak_by_group = pd.Series(dtype=float)

    table_rows = {}
    for group, value in current.items():
      row = {
          label: str(group),
          '평가금액 (원)': float(value),
      }
      if show_drawdown:
        drawdown_amount, drawdown_rate = calculate_drawdown(
            value, peak_by_group.get(group, np.nan)
        )
        row['고점 대비 하락 금액 (원)'] = drawdown_amount
        row['고점 대비 하락률 (%)'] = drawdown_rate
      table_rows[str(group)] = row

    for period_label, period_start, period_end in period_windows:
      cutoff = period_start - pd.Timedelta(days=1)
      baseline_rows = data[data['Date'] <= cutoff]
      if baseline_rows.empty:
        continue
      baseline_date = baseline_rows['Date'].max()
      start_values = baseline_rows[
          baseline_rows['Date'] == baseline_date
      ].groupby(group_column, dropna=False)['_summary_eval'].sum()
      interval_rows = data[
          (data['Date'] > baseline_date)
          & (data['Date'] <= period_end)
      ]
      profits = interval_rows.groupby(group_column, dropna=False)[
          '_summary_profit'
      ].sum(min_count=1)

      is_ytd = period_label == '연간'
      if is_ytd and group_column in (
          'whose', 'account_type', 'account_num', '_owner_total'
      ):
        account_end = account_daily[
            account_daily['Date'] <= period_end
        ].sort_values('Date').drop_duplicates('account_num', keep='last')
        bj_end = account_end[account_end['whose'] == 'BJ'].copy()
        if group_column == '_owner_total':
          bj_end['_owner_total'] = 'BJ+SH 전체 합산'
        if not bj_end.empty:
          bj_profit_by_group = bj_end.groupby(group_column)[
              '_bj_ytd_profit'
          ].sum(min_count=1)
          bj_base_by_group = bj_end.groupby(group_column)[
              '_bj_ytd_base'
          ].sum(min_count=1)
          non_bj_rows = interval_rows[interval_rows['whose'] != 'BJ']
          non_bj_profit = non_bj_rows.groupby(
              group_column, dropna=False
          )['_summary_profit'].sum(min_count=1)
          non_bj_start = baseline_rows[
              baseline_rows['whose'] != 'BJ'
          ].groupby(group_column, dropna=False)['_summary_eval'].sum()
          all_groups = (
              set(non_bj_profit.index)
              | set(bj_profit_by_group.index)
              | set(start_values.index)
              | set(table_rows)
          )
          profits = pd.Series({
              group: (
                  non_bj_profit.get(group, 0)
                  + bj_profit_by_group.get(group, 0)
              )
              for group in all_groups
          })
          start_values = pd.Series({
              group: (
                  non_bj_start.get(group, 0)
                  + bj_base_by_group.get(group, 0)
              )
              for group in all_groups
          })

      for group in set(start_values.index) | set(profits.index) | set(table_rows):
        start_value = pd.to_numeric(
            pd.Series([start_values.get(group, 0)]), errors='coerce'
        ).iloc[0]
        profit = pd.to_numeric(
            pd.Series([profits.get(group, np.nan)]), errors='coerce'
        ).iloc[0]
        row = table_rows.setdefault(
            str(group),
            {label: str(group), '평가금액 (원)': np.nan},
        )
        row[f'평가손익 ({period_label}) (원)'] = profit
        row[f'수익률 ({period_label}) (%)'] = (
            profit / start_value * 100
            if pd.notna(profit) and pd.notna(start_value) and start_value > 0
            else np.nan
        )

    benchmark_names = tuple(summary_benchmark_map)
    if include_benchmarks:
      for benchmark_label in benchmark_names:
        row = {
            label: benchmark_label,
            '평가금액 (원)': np.nan,
        }
        if show_drawdown:
          row['고점 대비 하락 금액 (원)'] = np.nan
          row['고점 대비 하락률 (%)'] = benchmark_drawdown_rate(
              benchmark_label
          )
        for period_label, period_start, period_end in period_windows:
          row[f'평가손익 ({period_label}) (원)'] = np.nan
          row[f'수익률 ({period_label}) (%)'] = benchmark_return(
              benchmark_label, period_start, period_end
          )
        table_rows[benchmark_label] = row

    ordered_groups = sorted(
        (group for group in table_rows if group not in benchmark_names),
        key=str,
    )
    order = (
        list(benchmark_names) + ordered_groups
        if include_benchmarks else ordered_groups
    )
    columns = [
        label,
        '평가금액 (원)',
    ]
    if show_drawdown:
      columns.extend([
          '고점 대비 하락 금액 (원)',
          '고점 대비 하락률 (%)',
      ])
    columns.extend(
        f'수익률 ({period_label}) (%)'
        for period_label, _, _ in period_windows
    )
    columns.extend(
        f'평가손익 ({period_label}) (원)'
        for period_label, _, _ in period_windows
    )
    return pd.DataFrame(
        [table_rows[group] for group in order if group in table_rows]
    ).reindex(columns=columns).reset_index(drop=True)

  def render_clickable_table(table, label, key, clickable_values=None):
    if table.empty:
      st.info('선택 기간의 비교 데이터가 없습니다.')
      return []
    display_table = table.copy()
    return_columns = [
        f'수익률 ({period_label}) (%)'
        for period_label, _, _ in period_windows
    ]
    profit_columns = [
        f'평가손익 ({period_label}) (원)'
        for period_label, _, _ in period_windows
    ]
    cash_rows = (
        display_table[label].astype(str).eq('현금')
        if label == 'Category4'
        else display_table[label].astype(str).str.contains('현금', na=False)
        if label == '보유종목'
        else pd.Series(False, index=display_table.index)
    )
    display_table.loc[cash_rows, return_columns + profit_columns] = np.nan
    styled_table, column_config = style_trend_report_table(display_table)
    st.caption('체크박스로 행을 선택하면 하위 분류를 확인할 수 있습니다.')
    result = st.dataframe(
        styled_table,
        column_config=column_config,
        use_container_width=True,
        hide_index=True,
        on_select='rerun',
        selection_mode='multi-row',
        key=key,
    )
    selected_values = []
    for row_index in result.selection.rows:
      if row_index >= len(table):
        continue
      selected_value = str(table.iloc[row_index][label])
      if clickable_values is None or selected_value in clickable_values:
        selected_values.append(selected_value)
    return selected_values

  run_key = st.session_state.get('summary_calc_id', 'initial')
  root_columns = st.columns(layout_columns)
  whose_table = build_table(
      'whose', account_daily, 'WHOSE', include_benchmarks=True
  )
  owner_total_source = account_daily[
      account_daily['whose'].isin(['BJ', 'SH'])
  ].copy()
  if not owner_total_source.empty:
    owner_total_source['_owner_total'] = 'BJ+SH 전체 합산'
    owner_total_table = build_table(
        '_owner_total', owner_total_source, 'WHOSE'
    )
    whose_table = pd.concat(
        [whose_table, owner_total_table], ignore_index=True
    )
  category4_table = build_table(
      'category4', summary_data, 'Category4', include_benchmarks=True
  )

  with root_columns[0]:
    st.subheader('A. WHOSE > 계좌유형 > 계좌 > 보유종목')
    selectable_whose = set(account_daily['whose'].unique())
    selectable_whose.add('BJ+SH 전체 합산')
    selected_whose = render_clickable_table(
        whose_table,
        'WHOSE',
        f'summary_whose_{run_key}',
        clickable_values=selectable_whose,
    )
    if selected_whose:
      selected_account_owners = (
          {'BJ', 'SH'}
          if 'BJ+SH 전체 합산' in selected_whose
          else set(selected_whose)
      )
      st.markdown(f"#### {', '.join(selected_whose)} > 계좌유형별")
      whose_accounts = account_daily[
          account_daily['whose'].isin(selected_account_owners)
      ]
      account_type_table = build_table(
          'account_type', whose_accounts, '계좌유형'
      )
      selected_type = render_clickable_table(
          account_type_table,
          '계좌유형',
          f'summary_type_{run_key}_{"_".join(selected_whose)}',
      )
      if selected_type:
        st.markdown(
            f"#### {', '.join(selected_whose)} > "
            f"{', '.join(selected_type)} > 계좌별"
        )
        typed_accounts = whose_accounts[
            whose_accounts['account_type'].isin(selected_type)
        ]
        account_table = build_table(
            'account_num', typed_accounts, '계좌'
        )
        selected_account = render_clickable_table(
            account_table,
            '계좌',
            f'summary_account_{run_key}_{"_".join(selected_whose)}_'
            f'{"_".join(selected_type)}',
        )
        if selected_account:
          st.markdown(
              f"#### {', '.join(selected_account)} > 보유종목별"
          )
          account_holdings = summary_data[
              summary_data['account_num'].isin(selected_account)
          ]
          holding_table = build_table(
              'item_name', account_holdings, '보유종목'
          )
          render_clickable_table(
              holding_table,
              '보유종목',
              f'summary_holding_{run_key}_{"_".join(selected_account)}',
          )

  if layout_columns > 1:
    category_root = root_columns[1]
  else:
    category_root = st.container()
  with category_root:
    st.subheader('B. Category4 > 보유종목')
    selected_category4 = render_clickable_table(
        category4_table,
        'Category4',
        f'summary_category4_{run_key}',
        clickable_values=set(category4_table['Category4'])
        - set(summary_benchmark_map),
    )
    if selected_category4:
      st.markdown(
          f"#### {', '.join(selected_category4)} > 보유종목별"
      )
      category_holdings = summary_data[
          summary_data['category4'].isin(selected_category4)
      ]
      holding_table = build_table(
          'item_name', category_holdings, '보유종목'
      )
      render_clickable_table(
          holding_table,
          '보유종목',
          f'summary_category_holding_{run_key}_'
          f'{"_".join(selected_category4)}',
      )


# -----------------------------------------------------------------------------
# 4. Streamlit 대시보드 메인
# -----------------------------------------------------------------------------
st.set_page_config(page_title='원금 대비 평가액 TREND 관리', layout='wide')
st.title('📈 자산 평가액 및 수익률 분석 시스템')

menu = st.sidebar.selectbox(
    '메뉴 선택',
    [
        '트렌드 리포트',
        '일자별 총 평가 금액 항목별 분석',
        'SUMMARY',
        '계좌 별칭 관리',
        '종목 분류 관리',
        '포트폴리오 업로드',
        '원금 및 입출금 관리',
        '등록 데이터 조회 및 웹 수정',
        '데이터 백업 및 복구',
    ],
)

def menu_state_scope(menu_name):
  if menu_name in ('트렌드 리포트', '일자별 총 평가 금액 항목별 분석'):
    return 'trend'
  if menu_name == 'SUMMARY':
    return 'summary'
  if menu_name == '원금 및 입출금 관리':
    return 'cash_flow'
  return menu_name


def is_persistable_widget_value(value):
  scalar_types = (str, int, float, bool, date, datetime, type(None))
  if isinstance(value, scalar_types):
    return True
  if isinstance(value, (list, tuple)):
    return all(is_persistable_widget_value(item) for item in value)
  if isinstance(value, dict):
    return all(
        isinstance(key, (str, int, float, bool))
        and is_persistable_widget_value(item)
        for key, item in value.items()
    )
  return False


previous_menu = st.session_state.get('_active_menu')
if previous_menu != menu:
  previous_scope = menu_state_scope(previous_menu)
  current_scope = menu_state_scope(menu)
  if previous_scope:
    state_key = f'_menu_widget_state_{previous_scope}'
    saved_widget_state = dict(st.session_state.get(state_key, {}))
    prefixes_by_scope = {
        'trend': (
            'trend_', 'live_', 'pos_', 'stack_', 'sub_', 'ex_',
            'acc_filter_', 'cat4_filter_', 'total_stack_', 'fig_',
            'group_summary_', 'trend_report_views', 'daily_eval_',
        ),
        'summary': ('summary_',),
        'cash_flow': (
            'cf_', 'cash_flow_', 'init_p_', 'bj_year_end_value_',
        ),
    }
    prefixes = prefixes_by_scope.get(previous_scope)
    for key, value in list(st.session_state.items()):
      matches_scope = (
          key.startswith(prefixes)
          if prefixes is not None
          else not key.startswith(('_', '$'))
      )
      is_editor_state = key.endswith('_data_editor') or key.endswith(
          '_editor'
      )
      if (
          matches_scope
          and not is_editor_state
          and is_persistable_widget_value(value)
      ):
        saved_widget_state[key] = value
    for editor_key in (
        'cash_flow_data_editor',
        'portfolio_data_editor',
        'item_category_data_editor',
    ):
      saved_widget_state.pop(editor_key, None)
    st.session_state[state_key] = saved_widget_state
  if current_scope:
    saved_widget_state = st.session_state.get(
        f'_menu_widget_state_{current_scope}', {}
    )
    for key, value in saved_widget_state.items():
      if key.endswith('_data_editor') or key.endswith('_editor'):
        continue
      st.session_state[key] = value
  st.session_state['_active_menu'] = menu


def save_active_query_conditions(page):
  conditions = load_query_conditions(page)
  value_map = {
      'trend_sel_whose': 'whose',
      'trend_sel_account_types': 'account_types',
      'trend_sel_category1': 'category1',
      'trend_sel_category2': 'category2',
      'trend_sel_category4': 'category4',
      'trend_sel_accs': 'accounts',
      'trend_view_types': 'view_types',
      'trend_sel_bm': 'benchmarks',
      'trend_freq_str': 'frequency',
  }
  for state_key, saved_key in value_map.items():
    if state_key in st.session_state:
      conditions[saved_key] = st.session_state[state_key]
  prefix = 'summary' if page == 'summary' else 'trend'
  for date_name in ('start_date', 'end_date'):
    state_key = f'{prefix}_{date_name}_input'
    value = st.session_state.get(
        state_key, st.session_state.get(f'{prefix}_{date_name}')
    )
    if isinstance(value, (date, datetime)):
      conditions[date_name] = value.isoformat()
    elif isinstance(value, str) and value:
      conditions[date_name] = value[:10]
  if conditions:
    save_query_conditions(page, conditions)


query_page = {
    '트렌드 리포트': 'trend',
    '일자별 총 평가 금액 항목별 분석': 'trend',
    'SUMMARY': 'summary',
}.get(menu)
previous_query_page = st.session_state.get('_active_query_page')
if previous_query_page and previous_query_page != query_page:
  save_active_query_conditions(previous_query_page)

if query_page is None:
  st.session_state['_active_query_page'] = None
  st.session_state['_query_condition_restore_pending'] = False
elif st.session_state.get('_active_query_page') != query_page:
  saved_conditions = load_query_conditions(query_page)
  if saved_conditions:
    restored_values = {
        'trend_sel_whose': 'whose',
        'trend_sel_account_types': 'account_types',
        'trend_sel_category1': 'category1',
        'trend_sel_category2': 'category2',
        'trend_sel_category4': 'category4',
        'trend_sel_accs': 'accounts',
        'trend_view_types': 'view_types',
        'trend_sel_bm': 'benchmarks',
        'trend_freq_str': 'frequency',
    }
    for state_key, saved_key in restored_values.items():
      if saved_key in saved_conditions:
        st.session_state[state_key] = saved_conditions[saved_key]
    for date_name in ('start_date', 'end_date'):
      saved_date = saved_conditions.get(date_name)
      if saved_date:
        parsed_date = date.fromisoformat(saved_date)
        if query_page == 'summary':
          st.session_state[f'summary_{date_name}'] = parsed_date
          st.session_state[f'summary_{date_name}_input'] = parsed_date
        else:
          st.session_state[f'trend_{date_name}'] = parsed_date
          st.session_state[f'trend_{date_name}_input'] = parsed_date
  st.session_state['_query_condition_restore_pending'] = bool(
      saved_conditions
  )
  st.session_state['_active_query_page'] = query_page

alias_map = get_account_aliases()

bm_ticker_map = {
    '미국 SPY': 'SPY',
    '미국 QQQ': 'QQQ',
    '한국 KOSPI': '^KS11',
    'KRW/USD 환율': 'KRW=X',
}

summary_benchmark_map = {
    'S&P 500': '^GSPC',
    '나스닥 종합': '^IXIC',
    '나스닥 100': '^NDX',
    '다우 존스': '^DJI',
}

bm_styles = {
    '미국 SPY': dict(color='#7f7f7f', dash='dash'),
    '미국 QQQ': dict(color='#17becf', dash='dash'),
    '한국 KOSPI': dict(color='#e377c2', dash='dash'),
    'KRW/USD 환율': dict(color='#2ca02c', dash='dashdot'),
}

# -----------------------------------------------------------------------------
# 메뉴 1: 트렌드 리포트
# -----------------------------------------------------------------------------
if menu in (
    '트렌드 리포트',
    '일자별 총 평가 금액 항목별 분석',
    'SUMMARY',
):
  st.header(
      '📊 기간별 자산·지수 비교'
      if menu == 'SUMMARY'
      else '📊 일자별 총 평가 금액 항목별 분석'
      if menu == '일자별 총 평가 금액 항목별 분석'
      else '📊 원금 vs 평가액 트렌드 분석'
  )

  conn = get_connection()
  pf_df = pd.read_sql('SELECT * FROM portfolio', conn)
  init_p_df = pd.read_sql('SELECT * FROM initial_principal', conn)
  year_end_value_df = pd.read_sql('SELECT * FROM account_year_end_value', conn)
  cf_df = pd.read_sql('SELECT * FROM cash_flow', conn)
  conn.close()

  if pf_df.empty:
    st.warning(
        '등록된 포트폴리오가 없습니다. [포트폴리오 업로드] 메뉴에서 엑셀'
        ' 파일을 먼저 등록해 주세요.'
    )
  else:
    cols_to_extract = ['broker', 'account_num', 'account_type']
    if 'whose' in pf_df.columns:
        cols_to_extract.append('whose')
        
    acc_info_df = pf_df[cols_to_extract].drop_duplicates(subset=['account_num']).copy()
    
    whose_mapping = {}
    for _, row in acc_info_df.iterrows():
      acc_num = str(row['account_num'])
      whose_mapping[acc_num] = resolve_account_whose(
          acc_num, row.get('whose'), row.get('broker'), alias_map
      )
            
    acc_info_df['whose'] = acc_info_df['account_num'].map(whose_mapping)
    all_whose_options = sorted(acc_info_df['whose'].dropna().unique().tolist())

    min_rec_date = pd.to_datetime(pf_df['record_date']).min().date()
    max_rec_date = date.today()

    today = date.today()
    first_day_of_curr_month = date(today.year, today.month, 1)
    prev_month_end = first_day_of_curr_month - timedelta(days=1)

    freq_options = TREND_FREQUENCY_OPTIONS
    saved_freq = st.session_state.get(
        'trend_freq_str', '일간 (주말 제외)'
    )
    if saved_freq not in freq_options:
      saved_freq = '일간 (주말 제외)'
    st.session_state['trend_freq_str'] = saved_freq
    bm_options = ['미국 SPY', '미국 QQQ', '한국 KOSPI', 'KRW/USD 환율']

    all_view_types = [
        '전체 합산',
        '계좌별',
        '증권사(Broker)별',
        '계좌유형별',
        'Category 1별',
        'Category 2별',
        'Category 4별',
        '보유항목별',
    ]

    st.subheader('⚙ 분석 조건 설정')

    if 'trend_sel_whose' not in st.session_state:
      st.session_state['trend_sel_whose'] = all_whose_options
    else:
      st.session_state['trend_sel_whose'] = [
          value
          for value in st.session_state['trend_sel_whose']
          if value in all_whose_options
      ]

    selected_whose = st.multiselect(
        '👤 WHOSE 선택 (우선순위)',
        options=all_whose_options,
        key='trend_sel_whose',
        help='선택한 WHOSE 소유의 계좌만 아래 계좌 선택 목록에 표시됩니다.',
    )

    def normalize_filter_value(value, empty_label):
      if pd.isna(value) or str(value).strip().lower() in ('', 'nan'):
        return empty_label
      return str(value).strip()

    if 'currency' in pf_df.columns:
      pf_df['currency'] = pf_df['currency'].map(normalize_currency)
    item_inventory_df = (
        pf_df.sort_values('record_date', ascending=False)
        .drop_duplicates(subset=['account_num', 'item_name', 'ticker', 'currency'])
        .copy()
    )
    item_inventory_df['account_num'] = item_inventory_df['account_num'].astype(str)
    item_inventory_df['category1_filter'] = item_inventory_df['category1'].map(
        lambda value: normalize_filter_value(value, '미분류')
    )
    item_inventory_df['category2_filter'] = item_inventory_df['category2'].map(
        lambda value: normalize_filter_value(value, '미분류')
    )
    item_inventory_df['category4_filter'] = item_inventory_df['category4'].map(
        lambda value: normalize_filter_value(value, '미분류')
    )
    item_inventory_df['whose_filter'] = item_inventory_df['account_num'].map(
        whose_mapping
    )

    whose_sig = tuple(selected_whose)
    whose_items_df = item_inventory_df[
        item_inventory_df['whose_filter'].isin(selected_whose)
    ]
    whose_accounts_df = acc_info_df[
        acc_info_df['whose'].isin(selected_whose)
    ]
    account_type_options = sorted({
        normalize_filter_value(value, '미지정')
        for value in whose_accounts_df['account_type']
    })
    category1_options = sorted(whose_items_df['category1_filter'].unique().tolist())
    category2_options = sorted(whose_items_df['category2_filter'].unique().tolist())
    category4_options = sorted(whose_items_df['category4_filter'].unique().tolist())

    restore_saved_filters = st.session_state.get(
        '_query_condition_restore_pending', False
    )
    if (
        st.session_state.get('_trend_filter_whose_sig') != whose_sig
        and not restore_saved_filters
    ):
      st.session_state['trend_sel_account_types'] = account_type_options
      st.session_state['trend_sel_category1'] = category1_options
      st.session_state['trend_sel_category2'] = category2_options
      st.session_state['trend_sel_category4'] = category4_options
    st.session_state['_trend_filter_whose_sig'] = whose_sig

    filter_options = {
        'trend_sel_account_types': account_type_options,
        'trend_sel_category1': category1_options,
        'trend_sel_category2': category2_options,
        'trend_sel_category4': category4_options,
    }
    for key, options in filter_options.items():
      selected_values = st.session_state.get(key, options)
      st.session_state[key] = [value for value in selected_values if value in options]

    filter_cols = st.columns(4)
    with filter_cols[0]:
      selected_account_types = st.multiselect(
          '계좌유형 필터',
          options=account_type_options,
          key='trend_sel_account_types',
      )
    with filter_cols[1]:
      selected_category1 = st.multiselect(
          'Category 1 필터',
          options=category1_options,
          key='trend_sel_category1',
      )
    with filter_cols[2]:
      selected_category2 = st.multiselect(
          'Category 2 필터',
          options=category2_options,
          key='trend_sel_category2',
      )
    with filter_cols[3]:
      selected_category4 = st.multiselect(
          'Category 4 필터',
          options=category4_options,
          key='trend_sel_category4',
      )

    matching_items_df = whose_items_df[
        whose_items_df['category1_filter'].isin(selected_category1)
        & whose_items_df['category2_filter'].isin(selected_category2)
        & whose_items_df['category4_filter'].isin(selected_category4)
    ]
    eligible_accounts = set(matching_items_df['account_num'])
    selected_account_type_set = set(selected_account_types)
    filtered_acc_info = whose_accounts_df[
        whose_accounts_df['account_num'].astype(str).isin(eligible_accounts)
        & whose_accounts_df['account_type'].map(
            lambda value: normalize_filter_value(value, '미지정')
        ).isin(selected_account_type_set)
    ]

    acc_options = []
    for _, row in filtered_acc_info.iterrows():
      acc_num = str(row['account_num'])
      alias = alias_map.get(acc_num, '')
      display_alias = (
          alias
          if alias
          else f'미지정별칭({acc_num[-4:] if len(acc_num)>=4 else acc_num})'
      )
      acc_type_str = (
          row['account_type']
          if ('account_type' in row and pd.notna(row['account_type']))
          else '미지정'
      )
      broker_str = (
          row['broker']
          if ('broker' in row and pd.notna(row['broker']))
          else '증권사미지정'
      )
      label = f'{broker_str} | {display_alias} [{acc_type_str}]'
      acc_options.append(label)

    account_filter_sig = (
        whose_sig,
        tuple(selected_account_types),
        tuple(selected_category1),
        tuple(selected_category2),
        tuple(selected_category4),
    )
    if (
        st.session_state.get('_trend_account_filter_sig') != account_filter_sig
        and not restore_saved_filters
    ):
      st.session_state['trend_sel_accs'] = acc_options
    else:
      valid_accs = [
          lbl
          for lbl in st.session_state.get('trend_sel_accs', acc_options)
          if lbl in acc_options
      ]
      st.session_state['trend_sel_accs'] = valid_accs
    st.session_state['_trend_account_filter_sig'] = account_filter_sig

    selected_acc_labels = st.multiselect(
        '조회할 계좌 선택 (WHOSE 연동)',
        options=acc_options,
        key='trend_sel_accs',
    )
    st.session_state['_query_condition_restore_pending'] = False

    option_freq = '일간 (매일)'
    with st.container():
      if menu == 'SUMMARY':
        st.info(
            '비교 지수: S&P 500, 나스닥 종합, 나스닥 100, 다우 존스. '
            '지수 수익률은 배당·환율 제외입니다.'
        )
        view_types = st.session_state.get('trend_view_types', all_view_types)
        selected_bm = list(summary_benchmark_map)
      else:
        st.session_state.setdefault('trend_view_types', all_view_types)
        saved_benchmarks = st.session_state.get(
            'trend_sel_bm', bm_options
        )
        trend_benchmark_default = [
            benchmark
            for benchmark in saved_benchmarks
            if benchmark in bm_options
        ]
        if not trend_benchmark_default:
          trend_benchmark_default = bm_options
        st.session_state['trend_sel_bm'] = trend_benchmark_default
        with st.container():
          view_types = st.multiselect(
              '표시할 트렌드 관점 선택',
              options=all_view_types,
              key='trend_view_types',
          )
          selected_bm = st.multiselect(
              '📈 비교 벤치마크 지수 선택 (차트에 함께 표시)',
              options=bm_options,
              key='trend_sel_bm',
              help='선택한 벤치마크 지수의 수익률 트렌드가 표시됩니다.',
          )

      if menu != 'SUMMARY':
        st.selectbox(
            '조회 시 기본 차트 표시 주기',
            options=freq_options,
            key='trend_freq_str',
            on_change=sync_global_chart_frequency_from_query,
            help='계산 후 모든 차트에 처음 적용할 표시 주기입니다. 각 차트에서 개별 변경할 수도 있습니다.',
        )

      d_col1, d_col2 = st.columns(2)
      with d_col1:
        if menu == 'SUMMARY':
          summary_start_default = date(today.year - 1, 12, 31)
          start_default = st.session_state.get(
              'summary_start_date', summary_start_default
          )
          start_label = '조회 시작일 (기본: 전년도 말)'
        else:
          start_default = st.session_state.get(
              'trend_start_date', prev_month_end
          )
          start_label = '조회 시작일'
        start_date = st.date_input(
            start_label,
            start_default,
            key='summary_start_date_input'
            if menu == 'SUMMARY' else 'trend_start_date_input',
        )
      with d_col2:
        if menu == 'SUMMARY':
          end_default = st.session_state.get('summary_end_date', today)
        else:
          end_default = st.session_state.get(
              'trend_end_date',
              max_rec_date if max_rec_date >= min_rec_date else min_rec_date,
          )
        end_date = st.date_input(
            '조회 종료일',
            end_default,
            key='summary_end_date_input'
            if menu == 'SUMMARY' else 'trend_end_date_input',
        )

      st.write('---')
      run_button = st.button(
          '🚀 데이터 계산 실행 (Run)',
          on_click=apply_query_chart_frequency
          if menu != 'SUMMARY' else None,
      )
      refresh_market_button = st.button(
          '🔄 시세 새로고침 후 계산',
          help='기본 계산은 15분간 시세 캐시를 사용합니다. 이 버튼은 시세를 다시 조회합니다.',
          on_click=apply_query_chart_frequency
          if menu != 'SUMMARY' else None,
      )

    if run_button or refresh_market_button:
      if menu == 'SUMMARY':
        st.session_state['summary_sel_bm'] = selected_bm
        st.session_state['summary_start_date'] = start_date
        st.session_state['summary_end_date'] = end_date
        st.session_state['summary_calc_id'] = datetime.now().strftime(
            '%Y%m%d%H%M%S%f'
        )
      else:
        st.session_state['trend_start_date'] = start_date
        st.session_state['trend_end_date'] = end_date
      save_query_conditions(
          query_page,
          {
              'whose': list(selected_whose),
              'account_types': list(selected_account_types),
              'category1': list(selected_category1),
              'category2': list(selected_category2),
              'category4': list(selected_category4),
              'accounts': list(selected_acc_labels),
              'view_types': list(view_types),
              'benchmarks': list(selected_bm),
              'frequency': st.session_state.get(
                  'trend_freq_str', '일간 (주말 제외)'
              ),
              'start_date': start_date.isoformat(),
              'end_date': end_date.isoformat(),
          },
      )

      selected_accounts = []
      for lbl in selected_acc_labels:
        parts = lbl.split('|')
        if len(parts) >= 2:
          b_name = parts[0].strip()
          rest = parts[1].strip()
          alias_part = rest.split('[')[0].strip()
          matched_rows = acc_info_df[acc_info_df['broker'] == b_name]
          for _, m_row in matched_rows.iterrows():
            m_acc = str(m_row['account_num'])
            m_alias = alias_map.get(m_acc, '')
            m_display = (
                m_alias
                if m_alias
                else f'미지정별칭({m_acc[-4:] if len(m_acc)>=4 else m_acc})'
            )
            if m_display == alias_part:
              selected_accounts.append(m_acc)
              break
      selected_accounts = list(set(selected_accounts))

      full_date_range = pd.date_range(start=start_date, end=end_date)

      if menu == 'SUMMARY':
        target_dates = pd.DatetimeIndex([pd.Timestamp(end_date)])
      else:
        target_dates = full_date_range

      target_dates = pd.DatetimeIndex(
          sorted(list(set(target_dates).union({pd.to_datetime(end_date)})))
      )

      filtered_pf_df = pf_df[
          pf_df['account_num'].astype(str).isin(selected_accounts)
      ].copy()
      filtered_pf_df['record_date'] = pd.to_datetime(
          filtered_pf_df['record_date'], errors='coerce'
      )
      filtered_pf_df = filtered_pf_df.dropna(subset=['record_date'])
      portfolio_by_account = {
          str(account_num): account_df
          for account_num, account_df in filtered_pf_df.groupby(
              filtered_pf_df['account_num'].astype(str), sort=False
          )
      }
      initial_principal_by_account = {}
      if not init_p_df.empty:
        initial_principal_by_account = (
            init_p_df.assign(
                _account_num=init_p_df['account_num'].astype(str)
            )
            .groupby('_account_num')['initial_amount']
            .sum()
            .to_dict()
        )
      account_info_by_account = {
          str(account_num): account_rows.iloc[0]
          for account_num, account_rows in acc_info_df.groupby(
              acc_info_df['account_num'].astype(str), sort=False
          )
      }
      baseline_by_account = {
          str(account_num): baseline_rows.iloc[0]
          for account_num, baseline_rows in year_end_value_df.groupby(
              year_end_value_df['account_num'].astype(str), sort=False
          )
      }
      record_dates = pd.to_datetime(
          filtered_pf_df['record_date'], errors='coerce'
      ).dropna()
      if menu in (
          'SUMMARY',
          '트렌드 리포트',
          '일자별 총 평가 금액 항목별 분석',
      ) and not record_dates.empty:
        history_start_date = record_dates.min()
        history_end_date = max(pd.Timestamp(end_date), record_dates.max())
      else:
        history_start_date = pd.Timestamp(start_date)
        history_end_date = pd.Timestamp(end_date)
      unique_tickers = filtered_pf_df['ticker'].dropna().unique().tolist()
      fetch_tickers = list(unique_tickers) + list(bm_ticker_map.values())
      fetch_tickers.extend(summary_benchmark_map.values())
      live_us_tickers = set()
      for ticker_value, currency in filtered_pf_df[
          ['ticker', 'currency']
      ].drop_duplicates().itertuples(index=False, name=None):
        ticker = format_ticker(ticker_value)
        if (
            normalize_currency(currency) == 'USD'
            and ticker
            and not ticker.endswith(('.KS', '.KQ'))
        ):
          live_us_tickers.add(ticker)
      selected_bj_accounts = [
          account for account in selected_accounts
          if whose_mapping.get(account) == 'BJ'
      ]
      selected_sh_accounts = [
          account for account in selected_accounts
          if whose_mapping.get(account) != 'BJ'
      ]
      annual_baseline_date = get_annual_baseline_date(end_date)
      use_snapshot_annual_baseline = (
          pd.Timestamp(end_date).year >= 2027
      )
      saved_baselines = dict(zip(
          year_end_value_df['account_num'].astype(str),
          year_end_value_df['baseline_amount'],
      ))
      missing_bj_baselines = [
          account for account in selected_bj_accounts
          if account not in saved_baselines or saved_baselines[account] <= 0
      ] if not use_snapshot_annual_baseline else []
      if missing_bj_baselines:
        st.warning(
            '다음 BJ 계좌의 2025년 말 평가금액이 미등록입니다. '
            '전체·계좌·증권사·계좌유형별 기준 손익은 해당 BJ 계좌를 제외하고 '
            '계산됩니다. 원금 및 입출금 관리에서 기준액을 입력해 주세요: '
            + ', '.join(missing_bj_baselines)
        )

      with st.spinner('최신 시세를 수집하고 트렌드를 계산 중입니다...'):
        fetch_tickers = list(dict.fromkeys(fetch_tickers))
        s_str = min(
            pd.Timestamp(start_date) - pd.Timedelta(days=10),
            history_start_date - pd.Timedelta(days=10),
        ).strftime('%Y-%m-%d')
        if (
            selected_bj_accounts
            and pd.Timestamp(end_date) >= pd.Timestamp(BJ_PORTFOLIO_ASSUMED_FROM)
        ):
          bj_history_start = (
              pd.Timestamp(BJ_PORTFOLIO_ASSUMED_FROM) - pd.Timedelta(days=10)
          ).strftime('%Y-%m-%d')
          s_str = min(s_str, bj_history_start)
        if (
            (selected_bj_accounts or selected_sh_accounts)
            and use_snapshot_annual_baseline
        ):
          sh_annual_history_start = (
              annual_baseline_date
              - pd.Timedelta(days=10)
          ).strftime('%Y-%m-%d')
          s_str = min(s_str, sh_annual_history_start)
        e_str = (history_end_date + pd.Timedelta(days=2)).strftime('%Y-%m-%d')
        market_data = fetch_market_data(
            fetch_tickers, s_str, e_str, force_refresh=refresh_market_button
        )
        market_price_index = build_market_price_index(market_data)
        missing_tickers = sorted(
            {
                ticker
                for raw_ticker in fetch_tickers
                for ticker in [format_ticker(raw_ticker)]
                if ticker and ticker not in market_price_index
            }
        )
        if missing_tickers:
          st.warning(
              f'{len(missing_tickers)}개 티커의 시세를 받지 못해 저장된 평가가격을 '
              '사용할 수 있습니다. 티커와 거래소 코드를 확인해 주세요: '
              + ', '.join(missing_tickers[:10])
              + (' 등' if len(missing_tickers) > 10 else '')
          )
        if (
            live_us_tickers
            and pd.Timestamp(end_date).date() == date.today()
        ):
          live_quote_failed = False
          try:
            live_prices = fetch_us_intraday_prices(
                live_us_tickers, force_refresh=refresh_market_button
            )
          except RuntimeError as e:
            st.warning(str(e))
            live_prices = {}
            live_quote_failed = True

          if live_prices:
            overlay_market_prices(
                market_price_index, live_prices, end_date
            )
            missing_live_tickers = sorted(
                live_us_tickers.difference(live_prices)
            )
            if missing_live_tickers:
              st.warning(
                  f'{len(missing_live_tickers)}개 미국 종목의 최신 장중 시세를 '
                  '받지 못해 일봉 종가를 사용합니다: '
                  + ', '.join(missing_live_tickers[:10])
                  + (' 등' if len(missing_live_tickers) > 10 else '')
              )
          elif not live_quote_failed:
            st.info(
                '미국 장중 시세가 없어 선택일의 최신 일봉 종가를 사용합니다.'
            )
        last_fx_rate = lookup_market_price(
            market_price_index, 'KRW=X', pd.Timestamp.max
        )
        cash_flow_index = build_cash_flow_index(cf_df)

      if menu == 'SUMMARY':
        target_dates = get_summary_calculation_dates(
            start_date,
            end_date,
            filtered_pf_df['record_date'],
            market_data.index,
        )

      if menu in (
          'SUMMARY',
          '트렌드 리포트',
          '일자별 총 평가 금액 항목별 분석',
      ):
        history_dates = pd.DatetimeIndex(
            pd.to_datetime(market_data.index, errors='coerce')
        ).dropna().normalize().unique()
        history_dates = history_dates[
            (history_dates >= history_start_date.normalize())
            & (history_dates <= history_end_date.normalize())
        ]
        if (
            pd.Timestamp(end_date).normalize()
            >= history_start_date.normalize()
        ):
          history_dates = history_dates.append(
              pd.DatetimeIndex([pd.Timestamp(end_date).normalize()])
          )
        history_dates = pd.DatetimeIndex(sorted(set(history_dates)))
      else:
        history_dates = pd.DatetimeIndex([])

      first_t_str = target_dates[0].strftime('%Y-%m-%d')
      usd_krw_first = None
      if 'KRW=X' in market_data.columns and not market_data.empty:
        if pd.to_datetime(first_t_str) in market_data.index:
          usd_krw_first = market_data.loc[pd.to_datetime(first_t_str), 'KRW=X']
        else:
          usd_krw_first = market_data['KRW=X'].asof(pd.to_datetime(first_t_str))

      if (
          pd.isna(usd_krw_first)
          or usd_krw_first is None
          or usd_krw_first <= 0
      ):
        if (
            'KRW=X' in market_data.columns
            and not market_data['KRW=X'].dropna().empty
        ):
          usd_krw_first = float(market_data['KRW=X'].dropna().iloc[0])
        else:
          usd_krw_first = 1350.0

      bj_fixed_fx_date = max(
          pd.Timestamp(start_date),
          pd.Timestamp(BJ_PORTFOLIO_ASSUMED_FROM),
      )
      bj_fixed_fx_rate = None
      if 'KRW=X' in market_data.columns and not market_data.empty:
        bj_fixed_fx_rate = market_data['KRW=X'].asof(
            bj_fixed_fx_date
        )
      if (
          bj_fixed_fx_rate is None
          or pd.isna(bj_fixed_fx_rate)
          or bj_fixed_fx_rate <= 0
      ):
        bj_fixed_fx_rate = usd_krw_first

      base_records = []
      history_eval_records = []
      for acc in selected_accounts:
        acc_meta = account_info_by_account.get(acc)
        broker_name = (
            acc_meta['broker']
            if (acc_meta is not None and 'broker' in acc_meta.index)
            else '미지정'
        )
        acc_type = (
            acc_meta['account_type']
            if (
                acc_meta is not None
                and 'account_type' in acc_meta.index
                and pd.notna(acc_meta['account_type'])
            )
            else '미지정'
        )

        acc_alias_val = alias_map.get(acc, '')
        acc_label = (
            acc_alias_val
            if acc_alias_val
            else f'미지정별칭({acc[-4:] if len(acc)>=4 else acc})'
        )

        whose_val = whose_mapping.get(acc, 'BJ')

        init_val = initial_principal_by_account.get(acc, 0)

        item_prev_prices = {}
        item_prev_fx = {}
        item_cum_pl = {}
        item_cum_pl_ex = {}

        account_pf_all = portfolio_by_account.get(
            acc, filtered_pf_df.iloc[0:0]
        )
        account_snapshot_index = build_snapshot_index(account_pf_all)
        account_baseline = baseline_by_account.get(acc)
        account_performance = {}
        if (
            whose_val == 'BJ'
            and (
                account_baseline is not None
                or use_snapshot_annual_baseline
            )
        ):
          baseline_row = account_baseline
          account_performance = build_bj_account_performance(
              acc,
              market_price_index,
              cash_flow_index,
              account_snapshot_index,
              (
                  0
                  if use_snapshot_annual_baseline
                  else baseline_row['baseline_amount']
              ),
              target_dates,
              end_date,
              option_freq,
              start_date,
              summary_mode=(menu == 'SUMMARY'),
              derive_baseline_from_snapshot=(
                  use_snapshot_annual_baseline
              ),
              annual_baseline_date=annual_baseline_date,
          )
        elif whose_val != 'BJ':
          account_performance = build_bj_account_performance(
              acc,
              market_price_index,
              cash_flow_index,
              account_snapshot_index,
              0,
              target_dates,
              end_date,
              option_freq,
              start_date,
              summary_mode=(menu == 'SUMMARY'),
              selection_only=True,
              derive_baseline_from_snapshot=(
                  use_snapshot_annual_baseline
              ),
              annual_baseline_date=annual_baseline_date,
          )

        account_pf_all_sorted = account_pf_all.sort_values('record_date', ascending=False)
        if 'currency' in account_pf_all_sorted.columns:
          account_pf_all_sorted['currency'] = account_pf_all_sorted['currency'].map(normalize_currency)
        unique_items_df = account_pf_all_sorted.drop_duplicates(subset=['item_name', 'ticker', 'currency'])
        all_account_items = unique_items_df[['item_name', 'ticker', 'category1', 'category2', 'category3', 'category4', 'currency']].to_dict('records')
        snapshot_item_lookups = {
            snapshot_date: {
                (
                    str(row.get('item_name')),
                    str(row.get('ticker')),
                    normalize_currency(row.get('currency')),
                ): row
                for row in snapshot_records
            }
            for snapshot_date, snapshot_records
            in account_snapshot_index['records'].items()
        }

        for history_date in history_dates:
          history_str = history_date.strftime('%Y-%m-%d')
          if account_snapshot_index['dates'].empty:
            continue
          earliest_snapshot_date = account_snapshot_index['dates'][0]
          if history_date < earliest_snapshot_date:
            continue
          historical_snapshot_date = get_snapshot_date_at_or_before(
              account_snapshot_index, history_date,
              fallback_earliest=False,
          )
          historical_pf_dict = snapshot_item_lookups.get(
              historical_snapshot_date, {}
          )

          fx_rate = lookup_market_price(
              market_price_index, 'KRW=X', history_date
          )
          if pd.isna(fx_rate) or fx_rate is None or fx_rate <= 0:
            fx_rate = last_fx_rate if last_fx_rate is not None else 1350.0

          for item_info in all_account_items:
            iname = item_info['item_name']
            ticker_value = item_info['ticker']
            currency = normalize_currency(item_info['currency'])
            item_key = (str(iname), str(ticker_value), currency)
            if item_key in historical_pf_dict:
              row = historical_pf_dict[item_key]
              quantity = (
                  row.get('quantity', 0)
                  if pd.notna(row.get('quantity')) else 0
              )
              fallback_price = (
                  row.get('current_price', 0)
                  if pd.notna(row.get('current_price')) else 0
              )
            else:
              quantity = 0
              fallback_price = 0
            if quantity == 0:
              continue
            ticker = format_ticker(ticker_value)
            price = 0.0
            if ticker is None:
              price = fallback_price
            else:
              market_price = lookup_market_price(
                  market_price_index, ticker, history_date
              )
              if market_price is not None:
                price = market_price
            if pd.isna(price) or price == 0:
              price = fallback_price

            category1 = normalize_filter_value(
                item_info.get('category1'), '미분류'
            )
            category2 = normalize_filter_value(
                item_info.get('category2'), '미분류'
            )
            category3 = normalize_filter_value(
                item_info.get('category3'), '미분류'
            )
            category4 = normalize_filter_value(
                item_info.get('category4'), '미분류'
            )
            if (
                category1 not in selected_category1
                or category2 not in selected_category2
                or category4 not in selected_category4
            ):
              continue
            item_name = get_display_item_name(
                iname,
                currency,
                item_info.get('category1'),
                category4,
            )
            local_value = quantity * price
            value = local_value * fx_rate if currency == 'USD' else local_value
            ex_fx_value = (
                local_value * usd_krw_first
                if currency == 'USD' else local_value
            )
            bj_ex_fx_value = (
                local_value * bj_fixed_fx_rate
                if currency == 'USD' else local_value
            )
            history_eval_records.append({
                'Date': history_str,
                'account_num': acc_label,
                'broker': broker_name,
                'account_type': acc_type,
                'category1': category1,
                'category2': category2,
                'category3': category3,
                'category4': category4,
                'item_name': item_name,
                'whose': whose_val,
                '총평가금액': value,
                '총평가금액_ex_fx': ex_fx_value,
                '총평가금액_bj_ex_fx': (
                    bj_ex_fx_value if whose_val == 'BJ' else ex_fx_value
                ),
            })

        for t_date in target_dates:
          t_str = t_date.strftime('%Y-%m-%d')

          usd_krw = lookup_market_price(
              market_price_index, 'KRW=X', t_date
          )
          if pd.isna(usd_krw) or usd_krw is None or usd_krw <= 0:
            usd_krw = last_fx_rate if last_fx_rate is not None else 1350.0

          indexed_cash_flows = cash_flow_index.get(
              normalize_account_num(acc)
          )
          in_flow = cash_flow_amount_through(
              indexed_cash_flows, t_date, 'deposit'
          )
          out_flow = cash_flow_amount_through(
              indexed_cash_flows, t_date, 'withdrawal'
          )
          principal = init_val + in_flow - out_flow

          current_snapshot_date = get_snapshot_date_at_or_before(
              account_snapshot_index, t_date, fallback_earliest=True
          )
          current_pf_dict = snapshot_item_lookups.get(
              current_snapshot_date, {}
          )

          total_acc_eval = 0
          total_acc_eval_ex_fx = 0
          item_eval_list = []

          for item_info in all_account_items:
            iname = item_info['item_name']
            tk = item_info['ticker']
            cat2 = normalize_filter_value(item_info.get('category2'), '미분류')
            cat1 = normalize_filter_value(item_info.get('category1'), '미분류')
            cat3 = normalize_filter_value(item_info.get('category3'), '미분류')
            cat4 = normalize_filter_value(item_info.get('category4'), '미분류')
            curr = normalize_currency(item_info['currency'])
            key = (str(iname), str(tk), curr)
            display_iname = get_display_item_name(iname, curr, item_info.get('category1'), cat4)
            item_bj_ex_fx_rate = (
                bj_fixed_fx_rate
                if whose_val == 'BJ'
                else usd_krw_first
            )

            if key in current_pf_dict:
              row = current_pf_dict[key]
              qty = row.get('quantity', 0) if pd.notna(row.get('quantity')) else 0
              base_price = row.get('current_price', 0) if pd.notna(row.get('current_price')) else 0
            else:
              qty = 0
              base_price = 0

            fmt_tk = format_ticker(tk)
            price = 0
            if fmt_tk is None or pd.isna(fmt_tk):
              price = base_price if base_price > 0 else 0
            else:
              market_price = lookup_market_price(
                  market_price_index, fmt_tk, t_date
              )
              if market_price is not None:
                price = market_price
              if pd.isna(price) or price == 0:
                price = base_price

            prev_p = item_prev_prices.get(key, price)
            prev_fx = item_prev_fx.get(key, usd_krw)
            price_diff = price - prev_p if prev_p is not None else 0
            fx_diff = usd_krw - prev_fx if prev_fx is not None else 0

            if curr == 'USD':
              period_pl = qty * (price_diff * usd_krw + prev_p * fx_diff)
            else:
              period_pl = price_diff * qty * 1.0

            period_pl_ex = price_diff * qty * usd_krw_first if curr == 'USD' else price_diff * qty * 1.0
            period_pl_bj_ex_fx = (
                price_diff * qty * item_bj_ex_fx_rate
                if curr == 'USD' else price_diff * qty * 1.0
            )

            cum_pl = item_cum_pl.get(key, 0.0) + period_pl
            cum_pl_ex = item_cum_pl_ex.get(key, 0.0) + period_pl_ex

            item_prev_prices[key] = price
            item_prev_fx[key] = usd_krw
            item_cum_pl[key] = cum_pl
            item_cum_pl_ex[key] = cum_pl_ex

            item_eval = qty * price * usd_krw if curr == 'USD' else qty * price
            item_eval_ex = qty * price * usd_krw_first if curr == 'USD' else qty * price
            item_eval_bj_ex_fx = (
                qty * price * item_bj_ex_fx_rate
                if curr == 'USD' else qty * price
            )

            item_return = ((price - prev_p) / prev_p * 100) if (prev_p and prev_p > 0) else 0.0

            total_acc_eval += item_eval
            total_acc_eval_ex_fx += item_eval_ex

            if qty > 0 or abs(cum_pl) > 1e-5:
              item_eval_list.append((
                  display_iname, cat1, cat2, cat3, cat4, item_eval,
                  item_eval_ex, item_eval_bj_ex_fx, cum_pl, cum_pl_ex,
                  period_pl, period_pl_bj_ex_fx, item_return, qty,
              ))

          item_count = len(item_eval_list)
          item_eval_list = [
              item
              for item in item_eval_list
              if item[1] in selected_category1
              and item[2] in selected_category2
              and item[4] in selected_category4
          ]
          for (
              item_name, cat1, cat2, cat3, cat4, item_eval, item_eval_ex,
              item_eval_bj_ex_fx, cum_pl, cum_pl_ex, period_pl,
              period_pl_bj_ex_fx, item_ret, qty,
          ) in item_eval_list:
            if total_acc_eval > 0:
              ratio = item_eval / total_acc_eval
            else:
              ratio = 1.0 / item_count if item_count > 0 else 0

            if total_acc_eval_ex_fx > 0:
              ratio_ex = item_eval_ex / total_acc_eval_ex_fx
            else:
              ratio_ex = 1.0 / item_count if item_count > 0 else 0

            item_principal = principal * ratio
            item_principal_ex = principal * ratio_ex
            account_metrics = account_performance.get(t_str, {})

            base_records.append({
                'Date': t_str,
                'account_num': acc_label,
                'broker': broker_name,
                'account_type': acc_type,
                'category1': cat1,
                'category2': cat2,
                'category3': cat3,
                'category4': cat4,
                'item_name': item_name,
                'whose': whose_val,
                '_holding_quantity': qty,
                '원금': item_principal,
                '평가손익': cum_pl,
                '총평가금액': item_eval,
                '주기별 평가손익': period_pl,
                '주기별 평가손익_ex_fx': period_pl_ex,
                '주기별 평가손익_bj_ex_fx': period_pl_bj_ex_fx,
                '주기별 수익률': item_ret,
                '원금_ex_fx': item_principal_ex,
                '평가손익_ex_fx': cum_pl_ex,
                '총평가금액_ex_fx': item_eval_ex,
                '총평가금액_bj_ex_fx': item_eval_bj_ex_fx,
                '계좌기준_주기손익': account_metrics.get('period_profit', np.nan),
                '계좌기준_누적손익': account_metrics.get('cumulative_profit', np.nan),
                '계좌기준_주기기준액': account_metrics.get('period_base', np.nan),
                '계좌기준_누적기준액': account_metrics.get('cumulative_base', np.nan),
                'BJ 선택구간_누적손익': account_metrics.get(
                    'selection_cumulative_profit', np.nan
                ),
                'BJ 선택구간_기준액': account_metrics.get(
                    'selection_base', np.nan
                ),
                '계좌기준_주기손익_ex_fx': account_metrics.get(
                    'period_profit_ex_fx', np.nan
                ),
                '계좌기준_누적손익_ex_fx': account_metrics.get(
                    'cumulative_profit_ex_fx', np.nan
                ),
                '계좌기준_주기기준액_ex_fx': account_metrics.get(
                    'period_base_ex_fx', np.nan
                ),
                '계좌기준_누적기준액_ex_fx': account_metrics.get(
                    'cumulative_base_ex_fx', np.nan
                ),
            })

      bm_calc_dict = {}
      for bm_label in selected_bm:
        tk = (
            summary_benchmark_map[bm_label]
            if menu == 'SUMMARY'
            else bm_ticker_map[bm_label]
        )
        if tk in market_data.columns and not market_data.empty:
          if menu == 'SUMMARY':
            benchmark_prices = market_data[tk].dropna()
            bm_df = pd.DataFrame({
                'Date_str': pd.to_datetime(
                    benchmark_prices.index
                ).strftime('%Y-%m-%d'),
                'Close': benchmark_prices.to_numpy(),
            })
          else:
            prices = []
            dates_str = []
            for t_date in target_dates:
              t_str = t_date.strftime('%Y-%m-%d')
              p = lookup_market_price(
                  market_price_index, tk, t_date
              )

              prices.append(p)
              dates_str.append(t_str)

            bm_df = (
                pd.DataFrame({'Date_str': dates_str, 'Close': prices})
                .ffill()
            )
          valid_benchmark_prices = bm_df['Close'].dropna()
          init_p = (
              valid_benchmark_prices.iloc[0]
              if not valid_benchmark_prices.empty else 0
          )

          bm_df['주기별 수익률'] = bm_df['Close'].pct_change() * 100
          bm_df['기간 누적 수익률'] = np.where(
              init_p > 0, ((bm_df['Close'] - init_p) / init_p) * 100, 0
          )
          bm_calc_dict[bm_label] = bm_df

      trend_index_returns = {}
      trend_index_drawdown_rates = {}
      if menu != 'SUMMARY':
        for benchmark_label, ticker in summary_benchmark_map.items():
          index_return = np.nan
          drawdown_rate = np.nan
          if ticker in market_data.columns and not market_data.empty:
            prices = pd.to_numeric(
                market_data[ticker], errors='coerce'
            ).dropna().sort_index()
            start_price = prices.asof(pd.Timestamp(start_date))
            end_price = prices.asof(pd.Timestamp(end_date))
            prices_through_end = prices[
                prices.index <= pd.Timestamp(end_date)
            ]
            drawdown_rate = calculate_price_drawdown_rate(
                prices_through_end
            )
            if (
                pd.notna(start_price)
                and pd.notna(end_price)
                and start_price > 0
            ):
              index_return = (end_price / start_price - 1) * 100
          trend_index_returns[benchmark_label] = index_return
          trend_index_drawdown_rates[benchmark_label] = drawdown_rate

      result_prefix = 'summary' if menu == 'SUMMARY' else 'trend'
      if result_prefix == 'trend':
        st.session_state['trend_index_returns'] = trend_index_returns
        st.session_state['trend_index_drawdown_rates'] = (
            trend_index_drawdown_rates
        )
      st.session_state[f'{result_prefix}_calc_df'] = pd.DataFrame(base_records)
      if result_prefix == 'trend':
        st.session_state['trend_calc_is_daily'] = True
      st.session_state[f'{result_prefix}_history_eval_df'] = pd.DataFrame(
          history_eval_records
      )
      st.session_state[f'{result_prefix}_bm_calc'] = bm_calc_dict
      st.session_state[f'{result_prefix}_market_sessions'] = [
          pd.Timestamp(session).strftime('%Y-%m-%d')
          for session in market_data.index
      ]

    if menu == 'SUMMARY':
      if (
          'summary_calc_df' not in st.session_state
          or st.session_state['summary_calc_df'].empty
      ):
        st.info('계좌와 비교 기준을 선택한 뒤 데이터 계산 실행을 눌러주세요.')
      else:
        render_summary_page(
            st.session_state['summary_calc_df'],
            st.session_state.get(
                'summary_history_eval_df', pd.DataFrame()
            ),
            st.session_state.get('summary_bm_calc', {}),
            st.session_state.get('summary_end_date', today),
            st.session_state.get('summary_market_sessions', []),
        )
      st.stop()

    if (
        'trend_calc_df' in st.session_state
        and not st.session_state['trend_calc_df'].empty
    ):
      calc_df = st.session_state['trend_calc_df']
      bm_calc_dict = st.session_state.get('trend_bm_calc', {})
      if not st.session_state.get('trend_calc_is_daily', False):
        st.info(
            '이전 계산 결과에는 일간 원본이 저장되어 있지 않습니다. '
            '주기 변경 기능을 사용하려면 데이터 계산을 한 번 다시 실행해 주세요.'
        )
      else:
        if (
            st.session_state.get('trend_global_display_frequency')
            not in TREND_FREQUENCY_OPTIONS
        ):
          st.session_state['trend_global_display_frequency'] = (
              st.session_state.get(
                  'trend_freq_str', '일간 (주말 제외)'
              )
          )
        frequency_col, apply_frequency_col = st.columns([2, 1])
        with frequency_col:
          st.selectbox(
              '전체 차트 표시 주기',
              options=TREND_FREQUENCY_OPTIONS,
              key='trend_global_display_frequency',
          )
        with apply_frequency_col:
          st.button(
              '전체 차트에 주기 적용',
              key='apply_global_chart_frequency',
              on_click=apply_global_chart_frequency,
              help='선택한 주기를 모든 차트에 적용합니다. 각 차트의 주기 선택기로 개별 변경도 가능합니다.',
          )
      active_views = st.session_state.get('trend_view_types', all_view_types)

      layout_setting = '1열 (기존 세로 배치)'
      global_legend_pos = st.session_state.get(
          'live_legend_pos', '하단 배치'
      )
      if menu != '일자별 총 평가 금액 항목별 분석':
        st.write('---')
        st.subheader('🖥️ 화면 디스플레이 설정 (실시간 반영)')

        disp_col1, disp_col2 = st.columns([2.5, 2.5])

        with disp_col1:
          layout_setting = st.selectbox(
              '🖥️ 차트 Layout 선택',
              options=[
                  '1열 (기존 세로 배치)',
                  '2열 (좌우 2개 분할)',
                  '3열 (좌우 3개 분할)',
              ],
              index=0,
              key='live_chart_layout',
          )

      def on_global_legend_change():
        new_val = st.session_state.get('live_legend_pos')
        if new_val:
          for k in list(st.session_state.keys()):
            if k.startswith('pos_'):
              st.session_state[k] = new_val
          st.session_state['_prev_live_legend_pos'] = new_val

      if '_prev_live_legend_pos' not in st.session_state:
        st.session_state['_prev_live_legend_pos'] = st.session_state.get('live_legend_pos', '하단 배치')
      elif (
          st.session_state.get('live_legend_pos')
          and st.session_state['live_legend_pos'] != st.session_state['_prev_live_legend_pos']
      ):
        on_global_legend_change()

      def get_chart_legend_idx(key_name, current_global_val, options_list):
        if key_name not in st.session_state:
          st.session_state[key_name] = current_global_val
        val = st.session_state.get(key_name, current_global_val)
        return options_list.index(val) if val in options_list else 0

      if menu != '일자별 총 평가 금액 항목별 분석':
        with disp_col2:
          global_legend_pos = st.selectbox(
              '📌 공통 범례(Legend) 기본 배치',
              options=['하단 배치', '우측 배치', '숨김'],
              index=0,
              key='live_legend_pos',
              on_change=on_global_legend_change,
              help='기본 범례 위치를 선택합니다. 각 차트별로 개별 변경도 가능합니다.',
          )

      num_cols = 1
      if '2열' in layout_setting:
        num_cols = 2
      elif '3열' in layout_setting:
        num_cols = 3

      # -------------------------------------------------------------------------
      # 그룹 요약 차트 (계좌별, 증권사별, 계좌유형별, Category 4별, 보유항목별)
      # -------------------------------------------------------------------------
      def draw_group_summary_charts(raw_df, group_col, prefix):
        history_eval_df = pd.DataFrame()
        selected_accounts_filter = []
        selected_cat4_filter = []
        st.markdown(f'### 📊 [{prefix}] 전체 종합 비교 분석')
        if raw_df['whose'].isin(['BJ', 'SH']).any():
          st.caption(
              '선택구간 누적손익은 조회 구간 첫 평가액 대비 증감입니다. '
              '연간 수익은 조회 종료일 직전 연도 12월 31일 평가액을 기준으로 '
              '입출금을 반영합니다. 2026년 조회에서는 BJ만 연간 지표를 표시하며, '
              'SH 계좌는 기준일 이전 평가 이력이 없으면 계산되지 않습니다. '
              '환차손 제외 연간 수익은 고정환율 기준 추정치입니다.'
          )

        # 계좌 필터 및 Category4 필터 조건 다중 선택 지원 (보유항목별 등)
        if group_col in ['category4', 'item_name']:
          all_accs = sorted(raw_df['account_num'].dropna().unique().tolist())
          all_cat4 = sorted(raw_df['category4'].dropna().unique().tolist())

          col_f1, col_f2 = st.columns(2)
          with col_f1:
            selected_accounts_filter = st.multiselect(
                f'📌 [{prefix}] 계좌 필터 선택 (전체 선택 시 전체 조회)',
                options=all_accs,
                default=all_accs,
                key=f'acc_filter_{prefix}',
                help='특정 계좌를 선택하면 해당 계좌에 대한 정보만 필터링되어 보여집니다.'
            )
          with col_f2:
            selected_cat4_filter = st.multiselect(
                f'📌 [{prefix}] Category 4 필터 선택 (전체 선택 시 전체 조회)',
                options=all_cat4,
                default=all_cat4,
                key=f'cat4_filter_{prefix}',
                help='특정 Category 4 항목을 선택하면 해당되는 항목만 필터링되어 보여집니다.'
            )

          if selected_accounts_filter:
            raw_df = raw_df[raw_df['account_num'].isin(selected_accounts_filter)]
          if selected_cat4_filter:
            raw_df = raw_df[raw_df['category4'].isin(selected_cat4_filter)]

          st.write('---')

        def get_grp_agg(use_ex_fx):
          df_curr = raw_df.copy()
          if use_ex_fx and '원금_ex_fx' in df_curr.columns:
            df_curr['원금'] = df_curr['원금_ex_fx']
            df_curr['평가손익'] = df_curr['평가손익_ex_fx']
            df_curr['총평가금액'] = df_curr['총평가금액_ex_fx']
            if (
                group_col in [
                    'account_num', 'broker', 'account_type',
                    'category1', 'category2',
                ]
                and '총평가금액_bj_ex_fx' in df_curr.columns
            ):
              bj_mask = df_curr['whose'] == 'BJ'
              df_curr.loc[bj_mask, '총평가금액'] = df_curr.loc[
                  bj_mask, '총평가금액_bj_ex_fx'
              ]

          if group_col in ['item_name', 'category4']:
            df_curr = df_curr[~df_curr['item_name'].str.contains('현금', na=False)]

          if group_col == 'item_name':
            df_curr = trim_item_history_after_last_holding(df_curr)

          if group_col == 'item_name':
            grp_agg = (
                df_curr.groupby(['Date', group_col])[
                    ['원금', '평가손익', '총평가금액', '주기별 평가손익', '주기별 수익률']
                ]
                .agg({
                    '원금': 'sum',
                    '평가손익': 'sum',
                    '총평가금액': 'sum',
                    '주기별 평가손익': 'sum',
                    '주기별 수익률': 'mean'
                })
                .reset_index()
            )
          elif group_col == 'category4':
            item_agg = (
                df_curr.groupby(['Date', 'category4', 'item_name'])[
                    ['원금', '평가손익', '총평가금액', '주기별 평가손익']
                ]
                .sum()
                .reset_index()
            )
            grp_agg = (
                item_agg.groupby(['Date', group_col])[
                    ['원금', '평가손익', '총평가금액', '주기별 평가손익']
                ]
                .sum()
                .reset_index()
            )
          else:
            grp_agg = (
                df_curr.groupby(['Date', group_col])[
                    ['원금', '평가손익', '총평가금액']
                ]
                .sum()
                .reset_index()
            )
            grp_agg['주기별 평가손익'] = grp_agg.groupby(group_col)['총평가금액'].diff()
            
            first_eval_val = grp_agg.groupby(group_col)['총평가금액'].transform('first')
            grp_agg['선택구간 누적손익'] = grp_agg['총평가금액'] - first_eval_val

            grp_agg['prev_eval'] = grp_agg.groupby(group_col)['총평가금액'].shift(1)
            grp_agg['prev_principal'] = grp_agg.groupby(group_col)['원금'].shift(1)
            grp_agg['period_cash_flow'] = grp_agg['원금'] - grp_agg['prev_principal']
            grp_agg['period_start_base'] = grp_agg['prev_eval'].fillna(grp_agg['총평가금액']) + grp_agg['period_cash_flow'].fillna(0)
            grp_agg['주기별 수익률'] = np.where(
                grp_agg['period_start_base'] > 0,
                (grp_agg['주기별 평가손익'] / grp_agg['period_start_base']) * 100,
                0
            )

          grp_agg['dt_temp'] = pd.to_datetime(grp_agg['Date'])
          grp_agg = grp_agg.sort_values([group_col, 'dt_temp'], ascending=True).reset_index(drop=True)
          grp_agg['Chart_Date'] = grp_agg['dt_temp'].dt.strftime('%Y-%m-%d')
          grp_agg.drop(columns=['dt_temp'], inplace=True)

          if group_col == 'category4':
            grp_agg['선택구간 누적손익'] = grp_agg['평가손익']
            grp_agg['prev_eval'] = grp_agg.groupby(group_col)[
                '총평가금액'
            ].shift(1)
            grp_agg['prev_principal'] = grp_agg.groupby(group_col)[
                '원금'
            ].shift(1)
            grp_agg['period_cash_flow'] = (
                grp_agg['원금'] - grp_agg['prev_principal']
            )
            grp_agg['period_start_base'] = (
                grp_agg['prev_eval'].fillna(grp_agg['총평가금액'])
                + grp_agg['period_cash_flow'].fillna(0)
            )
            grp_agg['주기별 수익률'] = np.where(
                grp_agg['period_start_base'] > 0,
                grp_agg['주기별 평가손익']
                / grp_agg['period_start_base'] * 100,
                0,
            )
            grp_agg['growth_factor'] = (
                1 + grp_agg['주기별 수익률'].fillna(0) / 100
            )
            grp_agg['누적_성장지수'] = grp_agg.groupby(group_col)[
                'growth_factor'
            ].cumprod()
            grp_agg['선택기간 누적 수익률'] = (
                grp_agg['누적_성장지수'] - 1
            ) * 100
          elif group_col == 'item_name':
            grp_agg['선택구간 누적손익'] = grp_agg['평가손익']
            grp_agg['growth_factor'] = 1 + (grp_agg['주기별 수익률'].fillna(0) / 100)
            grp_agg['누적_성장지수'] = grp_agg.groupby(group_col)['growth_factor'].cumprod()
            grp_agg['선택기간 누적 수익률'] = (grp_agg['누적_성장지수'] - 1) * 100
          else:
            grp_agg['growth_factor'] = 1 + (grp_agg['주기별 수익률'].fillna(0) / 100)
            grp_agg['누적_성장지수'] = grp_agg.groupby(group_col)['growth_factor'].cumprod()
            grp_agg['선택기간 누적 수익률'] = (grp_agg['누적_성장지수'] - 1) * 100

          if group_col in ['account_num', 'broker', 'account_type']:
            use_bj_ex_fx = use_ex_fx
            bj_period_col = (
                '계좌기준_주기손익_ex_fx'
                if use_bj_ex_fx else '계좌기준_주기손익'
            )
            bj_cumulative_col = (
                '계좌기준_누적손익_ex_fx'
                if use_bj_ex_fx else '계좌기준_누적손익'
            )
            bj_period_base_col = (
                '계좌기준_주기기준액_ex_fx'
                if use_bj_ex_fx else '계좌기준_주기기준액'
            )
            bj_cumulative_base_col = (
                '계좌기준_누적기준액_ex_fx'
                if use_bj_ex_fx else '계좌기준_누적기준액'
            )
            sh_rows = df_curr[df_curr['whose'] != 'BJ']
            sh_agg = (
                sh_rows.groupby(['Date', group_col])[
                    ['총평가금액', '원금']
                ]
                .sum()
                .reset_index()
                .sort_values([group_col, 'Date'])
            )
            sh_agg['sh_prev_eval'] = sh_agg.groupby(group_col)[
                '총평가금액'
            ].shift(1)
            sh_agg['sh_prev_principal'] = sh_agg.groupby(group_col)[
                '원금'
            ].shift(1)
            sh_agg['sh_period_cash_flow'] = (
                sh_agg['원금'] - sh_agg['sh_prev_principal']
            ).fillna(0)
            sh_agg['sh_period_profit'] = (
                sh_agg['총평가금액']
                - sh_agg['sh_prev_eval'].fillna(sh_agg['총평가금액'])
                - sh_agg['sh_period_cash_flow']
            )
            sh_agg['sh_cumulative_profit'] = (
                sh_agg['총평가금액']
                - sh_agg.groupby(group_col)['총평가금액'].transform('first')
                - (
                    sh_agg['원금']
                    - sh_agg.groupby(group_col)['원금'].transform('first')
                )
            )
            sh_agg['sh_start_value'] = sh_agg.groupby(group_col)[
                '총평가금액'
            ].transform('first')
            sh_agg['sh_period_base'] = (
                sh_agg['sh_prev_eval'].fillna(sh_agg['총평가금액'])
                + sh_agg['sh_period_cash_flow']
            )

            df_curr = ensure_bj_selection_metrics(
                df_curr, bj_cumulative_col, start_date
            )
            bj_rows = df_curr[
                (df_curr['whose'] == 'BJ')
                & df_curr[bj_cumulative_col].notna()
            ].drop_duplicates(['Date', 'account_num'])
            bj_agg = (
                bj_rows.groupby(['Date', group_col])[
                    [bj_period_col, bj_cumulative_col, bj_cumulative_base_col]
                ]
                .agg({
                    bj_period_col: lambda values: values.sum(min_count=1),
                    bj_cumulative_col: lambda values: values.sum(min_count=1),
                    bj_cumulative_base_col: lambda values: values.sum(min_count=1),
                })
                .reset_index()
                .rename(columns={
                    bj_period_col: 'bj_period_profit',
                    bj_cumulative_col: 'bj_cumulative_profit',
                    bj_cumulative_base_col: 'bj_start_value',
                })
            )
            bj_selection_metrics = (
                bj_rows.groupby(['Date', group_col])[
                    ['BJ 선택구간_누적손익', 'BJ 선택구간_기준액']
                ]
                .agg(lambda values: values.sum(min_count=1))
                .reset_index()
                .rename(columns={
                    'BJ 선택구간_누적손익': 'bj_selection_cumulative_profit',
                    'BJ 선택구간_기준액': 'bj_selection_base',
                })
            )
            bj_agg = bj_agg.merge(
                bj_selection_metrics[
                    [
                        'Date',
                        group_col,
                        'bj_selection_cumulative_profit',
                        'bj_selection_base',
                    ]
                ],
                on=['Date', group_col],
                how='left',
            )
            bj_period_bases = (
                bj_rows.groupby(['Date', group_col])[bj_period_base_col]
                .agg(lambda values: values.sum(min_count=1))
                .reset_index()
                .rename(columns={bj_period_base_col: 'bj_period_base'})
            )
            bj_agg = bj_agg.merge(
                bj_period_bases, on=['Date', group_col], how='left'
            )

            annual_account_rows = df_curr.drop_duplicates(
                ['Date', 'account_num']
            )
            annual_metrics = (
                annual_account_rows.groupby(['Date', group_col])[
                    [bj_cumulative_col, bj_cumulative_base_col]
                ]
                .agg(lambda values: values.sum(min_count=1))
                .reset_index()
                .rename(columns={
                    bj_cumulative_col: '연간 누적손익',
                    bj_cumulative_base_col: '연간 누적기준액',
                })
            )
            combined = sh_agg.merge(
                bj_agg, on=['Date', group_col], how='outer'
            )
            combined = combined.merge(
                annual_metrics, on=['Date', group_col], how='outer'
            )
            combined['주기별 평가손익'] = combined[
                ['sh_period_profit', 'bj_period_profit']
            ].sum(axis=1, min_count=1)
            use_bj_selection_period = (
                pd.Timestamp(start_date)
                >= pd.Timestamp(BJ_PORTFOLIO_ASSUMED_FROM)
            )
            bj_selected_profit_col = (
                'bj_selection_cumulative_profit'
                if use_bj_selection_period else 'bj_cumulative_profit'
            )
            bj_selected_base_col = (
                'bj_selection_base'
                if use_bj_selection_period else 'bj_start_value'
            )
            combined['선택구간 누적손익'] = combined[
                ['sh_cumulative_profit', bj_selected_profit_col]
            ].sum(axis=1, min_count=1)
            combined['선택구간 기준액'] = (
                combined['sh_start_value'].fillna(0)
                + combined[bj_selected_base_col].fillna(0)
            )
            combined['연간 수익률'] = np.where(
                combined['연간 누적기준액'] > 0,
                combined['연간 누적손익']
                / combined['연간 누적기준액'] * 100,
                np.nan,
            )
            combined['주기기준액'] = combined[
                ['sh_period_base', 'bj_period_base']
            ].sum(axis=1, min_count=1)
            combined['has_bj_baseline'] = combined['bj_cumulative_profit'].notna()

            grp_agg = grp_agg.merge(
                combined[
                    [
                        'Date',
                        group_col,
                        '주기별 평가손익',
                        '선택구간 누적손익',
                        '선택구간 기준액',
                        '연간 누적손익',
                        '연간 누적기준액',
                        '연간 수익률',
                        '주기기준액',
                        'has_bj_baseline',
                    ]
                ],
                on=['Date', group_col],
                how='left',
                suffixes=('', '_corrected'),
            )
            grp_agg['주기별 평가손익'] = grp_agg[
                '주기별 평가손익_corrected'
            ].where(
                grp_agg['주기별 평가손익_corrected'].notna(),
                np.nan,
            )
            grp_agg['선택구간 누적손익'] = grp_agg[
                '선택구간 누적손익_corrected'
            ]

            grp_agg['prev_eval'] = grp_agg.groupby(group_col)[
                '총평가금액'
            ].shift(1)
            grp_agg['prev_principal'] = grp_agg.groupby(group_col)['원금'].shift(1)
            grp_agg['period_cash_flow'] = (
                grp_agg['원금'] - grp_agg['prev_principal']
            )
            grp_agg['period_start_base'] = (
                grp_agg['prev_eval'].fillna(grp_agg['총평가금액'])
                + grp_agg['period_cash_flow'].fillna(0)
            )
            grp_agg['주기별 수익률'] = np.where(
                grp_agg['주기기준액'] > 0,
                grp_agg['주기별 평가손익'] / grp_agg['주기기준액'] * 100,
                np.nan,
            )
            if use_bj_selection_period:
              corrected_growth_factor = 1 + (
                  grp_agg['주기별 수익률'].fillna(0) / 100
              )
              selected_period_mask = (
                  pd.to_datetime(grp_agg['Date'], errors='coerce')
                  >= pd.Timestamp(start_date)
              )
              selected_period_returns = grp_agg.loc[
                  selected_period_mask
              ].assign(
                  _corrected_growth_factor=corrected_growth_factor.loc[
                      selected_period_mask
                  ]
              )
              corrected_cumulative_return = (
                  selected_period_returns
                  .groupby(group_col)['_corrected_growth_factor']
                  .cumprod()
                  .sub(1)
                  .mul(100)
                  .reindex(grp_agg.index)
              )
            else:
              corrected_cumulative_return = np.where(
                  grp_agg['선택구간 기준액'] > 0,
                  grp_agg['선택구간 누적손익']
                  / grp_agg['선택구간 기준액'] * 100,
                  0,
              )
            grp_agg['선택기간 누적 수익률'] = np.where(
                grp_agg['has_bj_baseline'],
                corrected_cumulative_return,
                grp_agg['선택기간 누적 수익률'],
            )
            grp_agg.drop(
                columns=[
                    '주기별 평가손익_corrected',
                    '선택구간 누적손익_corrected',
                ],
                inplace=True,
            )

          elif group_col in ['category1', 'category2']:
            category2_period_col = (
                '주기별 평가손익_bj_ex_fx'
                if use_ex_fx
                else '주기별 평가손익'
            )
            sh_rows = df_curr[df_curr['whose'] != 'BJ']
            sh_agg = (
                sh_rows.groupby(['Date', group_col])[
                    ['총평가금액', '원금']
                ]
                .sum()
                .reset_index()
                .sort_values([group_col, 'Date'])
            )
            sh_agg['sh_period_profit'] = sh_agg.groupby(group_col)[
                '총평가금액'
            ].diff()
            sh_agg['sh_cumulative_profit'] = (
                sh_agg['총평가금액']
                - sh_agg.groupby(group_col)['총평가금액'].transform('first')
            )

            bj_rows = df_curr[
                (df_curr['whose'] == 'BJ')
                & (df_curr['Date'] >= BJ_PORTFOLIO_ASSUMED_FROM)
            ]
            bj_agg = (
                bj_rows.groupby(['Date', group_col])[category2_period_col]
                .sum()
                .reset_index()
                .sort_values([group_col, 'Date'])
            )
            bj_agg['bj_cumulative_profit'] = bj_agg.groupby(group_col)[
                category2_period_col
            ].cumsum()
            bj_agg.loc[
                bj_agg['Date'] == BJ_PORTFOLIO_ASSUMED_FROM,
                category2_period_col,
            ] = np.nan
            bj_agg.rename(
                columns={category2_period_col: 'bj_period_profit'},
                inplace=True,
            )
            combined = sh_agg.merge(
                bj_agg, on=['Date', group_col], how='outer'
            )
            combined['주기별 평가손익'] = combined[
                ['sh_period_profit', 'bj_period_profit']
            ].sum(axis=1, min_count=1)
            combined['선택구간 누적손익'] = combined[
                ['sh_cumulative_profit', 'bj_cumulative_profit']
            ].sum(axis=1, min_count=1)
            grp_agg = grp_agg.merge(
                combined[
                    ['Date', group_col, '주기별 평가손익', '선택구간 누적손익']
                ],
                on=['Date', group_col],
                how='left',
                suffixes=('', '_corrected'),
            )
            grp_agg['주기별 평가손익'] = grp_agg[
                '주기별 평가손익_corrected'
            ]
            grp_agg['선택구간 누적손익'] = grp_agg[
                '선택구간 누적손익_corrected'
            ]
            grp_agg['prev_eval'] = grp_agg.groupby(group_col)[
                '총평가금액'
            ].shift(1)
            grp_agg['주기별 수익률'] = np.where(
                grp_agg['prev_eval'] > 0,
                grp_agg['주기별 평가손익'] / grp_agg['prev_eval'] * 100,
                0,
            )
            grp_agg.drop(
                columns=[
                    '주기별 평가손익_corrected',
                    '선택구간 누적손익_corrected',
                ],
                inplace=True,
            )

          if 'prev_eval' not in grp_agg.columns:
            grp_agg['prev_eval'] = grp_agg.groupby(group_col)[
                '총평가금액'
            ].shift(1)
          if 'period_start_base' not in grp_agg.columns:
            grp_agg['prev_principal'] = grp_agg.groupby(group_col)[
                '원금'
            ].shift(1)
            grp_agg['period_cash_flow'] = (
                grp_agg['원금'] - grp_agg['prev_principal']
            )
            grp_agg['period_start_base'] = (
                grp_agg['prev_eval'].fillna(grp_agg['총평가금액'])
                + grp_agg['period_cash_flow'].fillna(0)
            )
          if group_col in [
              'account_num', 'broker', 'account_type'
          ] and '주기기준액' in grp_agg.columns:
            grp_agg['합산기준액'] = grp_agg['주기기준액']
          elif group_col in ['category1', 'category2']:
            grp_agg['합산기준액'] = grp_agg['prev_eval'].where(
                grp_agg['prev_eval'] > 0, grp_agg['period_start_base']
            )
          else:
            grp_agg['합산기준액'] = grp_agg['period_start_base']

          return grp_agg

        grp_agg_def = get_grp_agg(False)
        date_order_list = sorted(grp_agg_def['Chart_Date'].unique().tolist())

        latest_date = raw_df['Date'].max()
        latest_df = raw_df[raw_df['Date'] == latest_date]
        all_groups = grp_agg_def[group_col].unique()
        current_item_groups = set()
        if group_col == 'item_name':
          groups, current_item_groups = (
              order_groups_by_current_value(
                  latest_df, group_col, all_groups
              )
          )
          st.caption(
              '보유항목별 범례는 현재 보유 항목을 평가금액 순으로 표시하고, '
              '[미보유] 항목은 별도 구분합니다. 미보유 항목의 수익률은 '
              '마지막 보유일까지 표시합니다.'
          )
        else:
          group_order = (
              latest_df.groupby(group_col)['총평가금액']
              .sum()
              .sort_values(ascending=False)
              .index.tolist()
          )
          groups = group_order + [
              group for group in all_groups if group not in group_order
          ]

        def get_chart_group_label(group):
          return format_holding_group_label(
              group, group_col, current_item_groups
          )

        show_group_drawdown = group_col in ['account_num', 'account_type']
        st.markdown(f'### 📋 [{prefix}] 항목별 최종 핵심지표 요약 표')
        summary_caption = (
            '수익률·손익은 0 기준으로 양수는 녹색, 음수는 적색으로 표시합니다. '
            '평가금액·점유율은 파란색으로 표시하고, 같은 지표 단위 안에서 값이 클수록 '
            '배경색이 진해집니다.'
        )
        if show_group_drawdown:
          summary_caption += (
              ' 역대 고점대비 하락은 저장된 기간의 최고 일별 평가액과 '
              '종료일 평가액을 입출금 보정 없이 비교합니다.'
          )
        st.caption(summary_caption)
        ex_summary = st.toggle('🔀 환차손 제외 결과로 보기', key=f'ex_summary_{prefix}')
        show_bj_ex_fx_estimate = ex_summary
        annual_profit_label = (
            '연간 수익* (원)'
            if show_bj_ex_fx_estimate
            else '연간 수익 (원)'
        )
        annual_return_label = (
            '연간 수익률* (%)'
            if show_bj_ex_fx_estimate
            else '연간 수익률 (%)'
        )
        
        grp_agg_summary = get_grp_agg(ex_summary)
        history_eval_df = st.session_state.get(
            'trend_history_eval_df', pd.DataFrame()
        ).copy()
        if group_col in ['category4', 'item_name']:
          if selected_accounts_filter:
            history_eval_df = history_eval_df[
                history_eval_df['account_num'].isin(selected_accounts_filter)
            ]
          if selected_cat4_filter:
            history_eval_df = history_eval_df[
                history_eval_df['category4'].isin(selected_cat4_filter)
            ]
          history_eval_df = history_eval_df[
              ~history_eval_df['item_name'].str.contains('현금', na=False)
          ]
        history_eval_df = get_history_evaluation_values(
            history_eval_df,
            use_ex_fx=ex_summary,
            use_bj_fixed_fx=group_col in [
                'account_num', 'broker', 'account_type',
                'category1', 'category2',
            ],
        )
        history_group_peaks = (
            history_eval_df.groupby(
                ['Date', group_col], dropna=False
            )['_history_eval']
            .sum()
            .groupby(level=1, dropna=False)
            .max()
            if not history_eval_df.empty else pd.Series(dtype=float)
        )
        report_group_peaks = (
            grp_agg_summary.groupby(
                ['Date', group_col], dropna=False
            )['총평가금액']
            .sum()
            .groupby(level=1, dropna=False)
            .max()
        )
        history_group_peaks = pd.concat(
            [
                history_group_peaks.rename('history'),
                report_group_peaks.rename('report'),
            ],
            axis=1,
        ).max(axis=1)
        history_total_peak = (
            history_eval_df.groupby('Date')['_history_eval']
            .sum()
            .max()
            if not history_eval_df.empty else np.nan
        )
        report_total_peak = (
            grp_agg_summary.groupby('Date')['총평가금액'].sum().max()
        )
        history_total_peak = pd.Series(
            [history_total_peak, report_total_peak], dtype=float
        ).max()

        summary_table_data = []
        total_eval_sum = 0
        total_pl_sum = 0
        total_annual_base_sum = 0
        show_annual_columns = group_col not in [
            'category1', 'category2', 'category4', 'item_name'
        ]

        for grp in groups:
          sub = grp_agg_summary[grp_agg_summary[group_col] == grp]
          if not sub.empty:
            final_p_loss = sub['선택구간 누적손익'].iloc[-1]
            sub_latest = raw_df[(raw_df[group_col] == grp) & (raw_df['Date'] == latest_date)]
            if sub_latest.empty:
              final_eval = 0.0
            else:
              final_eval = sub['총평가금액'].iloc[-1]
              
            final_ret = sub['선택기간 누적 수익률'].iloc[-1]
            peak_eval = history_group_peaks.get(grp, np.nan)
            if show_group_drawdown:
              drawdown_amount, drawdown_rate = calculate_drawdown(
                  final_eval, peak_eval
              )
            else:
              drawdown_amount = drawdown_rate = np.nan

            final_annual_profit = (
                sub['연간 누적손익'].iloc[-1]
                if '연간 누적손익' in sub.columns else np.nan
            )
            final_annual_return = (
                sub['연간 수익률'].iloc[-1]
                if '연간 수익률' in sub.columns else np.nan
            )
            final_annual_base = (
                sub['연간 누적기준액'].iloc[-1]
                if '연간 누적기준액' in sub.columns else np.nan
            )

            total_eval_sum += final_eval
            total_pl_sum += final_p_loss if pd.notna(final_p_loss) else 0
            if pd.notna(final_annual_base):
              total_annual_base_sum += final_annual_base

            summary_row = {
                prefix: grp,
                '선택구간 누적 평가 손익 (원)': final_p_loss,
                '최종 기말 평가 금액 (원)': final_eval,
                '선택구간 누적 수익률 (%)': final_ret,
                '_eval': final_eval,
            }
            if show_group_drawdown:
              summary_row['고점 대비 하락 금액 (원)'] = drawdown_amount
              summary_row['고점 대비 하락률 (%)'] = drawdown_rate
            if show_annual_columns:
              summary_row[annual_profit_label] = final_annual_profit
              summary_row[annual_return_label] = final_annual_return
            summary_table_data.append(summary_row)

        if show_annual_columns:
          annual_profit_values = [
              row[annual_profit_label]
              for row in summary_table_data
              if pd.notna(row[annual_profit_label])
          ]
          total_annual_profit = (
              sum(annual_profit_values)
              if annual_profit_values else np.nan
          )
          total_annual_return = (
              total_annual_profit / total_annual_base_sum * 100
              if pd.notna(total_annual_profit) and total_annual_base_sum > 0
              else np.nan
          )
        else:
          total_annual_profit = total_annual_return = np.nan

        for row in summary_table_data:
          row['점유율 (%)'] = (row['_eval'] / total_eval_sum * 100) if total_eval_sum > 0 else 0
          del row['_eval']

        for benchmark_label, benchmark_return in st.session_state.get(
            'trend_index_returns', {}
        ).items():
          benchmark_row = {
              prefix: benchmark_label,
              '선택구간 누적 평가 손익 (원)': np.nan,
              '최종 기말 평가 금액 (원)': np.nan,
              '점유율 (%)': np.nan,
              '선택구간 누적 수익률 (%)': benchmark_return,
          }
          if show_group_drawdown:
            benchmark_row['고점 대비 하락 금액 (원)'] = np.nan
            benchmark_row['고점 대비 하락률 (%)'] = st.session_state.get(
                'trend_index_drawdown_rates', {}
            ).get(benchmark_label, np.nan)
          summary_table_data.append(benchmark_row)

        total_ret = calculate_combined_cumulative_return(
            grp_agg_summary, start_date=start_date
        )
        total_summary_row = {
            prefix: '전체 합산',
            '선택구간 누적 평가 손익 (원)': total_pl_sum,
            '최종 기말 평가 금액 (원)': total_eval_sum,
            '선택구간 누적 수익률 (%)': total_ret,
            '점유율 (%)': 100.0 if total_eval_sum > 0 else 0.0,
        }
        if show_group_drawdown:
          total_drawdown_amount, total_drawdown_rate = calculate_drawdown(
              total_eval_sum, history_total_peak
          )
          total_summary_row['고점 대비 하락 금액 (원)'] = total_drawdown_amount
          total_summary_row['고점 대비 하락률 (%)'] = total_drawdown_rate
        if show_annual_columns:
          total_summary_row[annual_profit_label] = total_annual_profit
          total_summary_row[annual_return_label] = total_annual_return
        summary_table_data.append(total_summary_row)

        summary_df = pd.DataFrame(summary_table_data)
        cols = [
            prefix,
            '선택구간 누적 평가 손익 (원)',
            '최종 기말 평가 금액 (원)',
            '점유율 (%)',
            '선택구간 누적 수익률 (%)',
        ]
        if show_group_drawdown:
          cols.extend([
              '고점 대비 하락 금액 (원)',
              '고점 대비 하락률 (%)',
          ])
        if show_annual_columns:
          cols.extend([annual_profit_label, annual_return_label])
        summary_df = summary_df[[c for c in cols if c in summary_df.columns]]

        summary_table, summary_column_config = style_trend_report_table(
            summary_df
        )
        if group_col == 'category4':
          st.caption('Category 4 행을 선택하면 아래에 해당 보유종목별 내역이 표시됩니다.')
          summary_selection = st.dataframe(
              summary_table,
              column_config=summary_column_config,
              use_container_width=True,
              hide_index=True,
              on_select='rerun',
              selection_mode='single-row',
              key=f'group_summary_selection_{prefix}',
          )
          selected_rows = summary_selection.selection.rows
          if selected_rows and selected_rows[0] < len(summary_df):
            selected_category = summary_df.iloc[selected_rows[0]][prefix]
            if selected_category != '전체 합산':
              st.markdown(f'#### 📦 [{selected_category}] 보유종목별 내역 ({latest_date})')
              holdings_df = latest_df[latest_df['category4'] == selected_category].copy()
              holdings_df = holdings_df[
                  ~holdings_df['item_name'].str.contains('현금', na=False)
              ]

              if ex_summary and '원금_ex_fx' in holdings_df.columns:
                period_return_col = '주기별 수익률'
                holdings_period_df = raw_df[
                    (raw_df['category4'] == selected_category)
                    & ~raw_df['item_name'].str.contains('현금', na=False)
                ].copy()
                holdings_period_df['평가손익'] = holdings_period_df['평가손익_ex_fx']
                holdings_period_df['총평가금액'] = holdings_period_df['총평가금액_ex_fx']
              else:
                period_return_col = '주기별 수익률'
                holdings_period_df = raw_df[
                    (raw_df['category4'] == selected_category)
                    & ~raw_df['item_name'].str.contains('현금', na=False)
                ].copy()

              if holdings_df.empty:
                st.info('선택한 Category 4에 표시할 보유종목이 없습니다.')
              else:
                holdings_period_df = (
                    holdings_period_df.groupby(
                        ['Date', 'item_name'], dropna=False
                    )[
                        [
                            '평가손익',
                            '총평가금액',
                            period_return_col,
                        ]
                    ]
                    .sum()
                    .reset_index()
                )
                holdings_period_df['growth_factor'] = (
                    1 + holdings_period_df[period_return_col].fillna(0) / 100
                )
                holdings_period_df = holdings_period_df.sort_values('Date')
                holdings_period_df['누적_성장지수'] = (
                    holdings_period_df.groupby('item_name', dropna=False)[
                        'growth_factor'
                    ].cumprod()
                )
                holdings_period_df['선택기간 누적 수익률'] = (
                    holdings_period_df['누적_성장지수'] - 1
                ) * 100

                holdings_summary = (
                    holdings_period_df.groupby('item_name', dropna=False).tail(1)
                    .rename(columns={
                        'item_name': '보유종목',
                        '평가손익': '선택구간 누적 평가 손익 (원)',
                        '총평가금액': '최종 기말 평가 금액 (원)',
                        '선택기간 누적 수익률': '선택구간 누적 수익률 (%)',
                    })
                    .copy()
                )
                holdings_summary['점유율 (%)'] = np.where(
                    total_eval_sum > 0,
                    holdings_summary['최종 기말 평가 금액 (원)']
                    / total_eval_sum
                    * 100,
                    0,
                )
                holdings_summary = holdings_summary.sort_values(
                    '최종 기말 평가 금액 (원)', ascending=False
                )
                holdings_summary = holdings_summary[
                    [
                        '보유종목',
                        '선택구간 누적 평가 손익 (원)',
                        '최종 기말 평가 금액 (원)',
                        '점유율 (%)',
                        '선택구간 누적 수익률 (%)',
                    ]
                ]
                holdings_summary_table, holdings_column_config = (
                    style_trend_report_table(holdings_summary)
                )
                st.dataframe(
                    holdings_summary_table,
                    column_config=holdings_column_config,
                    use_container_width=True,
                    hide_index=True,
                )
        else:
          st.dataframe(
              summary_table,
              column_config=summary_column_config,
              use_container_width=True,
              hide_index=True,
          )
        st.write('---')

        st.markdown(f'##### ⚙️ [{prefix}] 종합 차트별 범주 및 환율 옵션 설정')

        cb_c1, cb_c2, cb_c3, cb_c4 = st.columns(4)
        leg_pos_options = ['하단 배치', '우측 배치', '숨김']

        with cb_c1:
          pos_g1 = st.selectbox(
              '선택누적손익',
              leg_pos_options,
              index=get_chart_legend_idx(f'pos_g1_{prefix}', global_legend_pos, leg_pos_options),
              key=f'pos_g1_{prefix}',
          )
          ex_g1 = st.toggle('🔀 환차손제외', key=f'ex_g1_{prefix}')
        with cb_c2:
          pos_g2 = st.selectbox(
              '주기별손익',
              leg_pos_options,
              index=get_chart_legend_idx(f'pos_g2_{prefix}', global_legend_pos, leg_pos_options),
              key=f'pos_g2_{prefix}',
          )
          ex_g2 = st.toggle('🔀 환차손제외', key=f'ex_g2_{prefix}')
        with cb_c3:
          pos_g3 = st.selectbox(
              '주기별수익률',
              leg_pos_options,
              index=get_chart_legend_idx(f'pos_g3_{prefix}', global_legend_pos, leg_pos_options),
              key=f'pos_g3_{prefix}',
          )
          ex_g3 = st.toggle('🔀 환차손제외', key=f'ex_g3_{prefix}')
        with cb_c4:
          pos_g4 = st.selectbox(
              '기간누적수익률',
              leg_pos_options,
              index=get_chart_legend_idx(f'pos_g4_{prefix}', global_legend_pos, leg_pos_options),
              key=f'pos_g4_{prefix}',
          )
          ex_g4 = st.toggle('🔀 환차손제외', key=f'ex_g4_{prefix}')

        grp_agg_g1 = get_grp_agg(ex_g1)
        fig_sel_p = go.Figure()
        for grp in groups:
          sub = grp_agg_g1[grp_agg_g1[group_col] == grp]
          fig_sel_p.add_trace(
              go.Scatter(
                  x=sub['Chart_Date'],
                  y=sub['선택구간 누적손익'],
                  name=get_chart_group_label(grp),
                  mode='lines+markers',
                  meta=create_item_detail_meta(
                      group_col, grp, 'cumulative_profit', ex_g1
                  ),
                  hovertemplate='%{y:,.0f} 원',
              )
          )

        leg_cfg_g1, show_g1, margin_g1 = build_legend_config(pos_g1)
        suf_g1 = ' (환차손제외)' if ex_g1 else ''
        fig_sel_p.update_layout(
            title=dict(
                text=f'🔹 [{prefix}] 선택 구간 누적 평가손익 Trend{suf_g1}',
                y=0.95,
                x=0.01,
                xanchor='left',
                yanchor='top',
                yref='container',
            ),
            hovermode='closest',
            height=500,
            margin=margin_g1,
            showlegend=show_g1,
            legend=leg_cfg_g1,
        )
        fig_sel_p.update_xaxes(
            type='category',
            categoryorder='array',
            categoryarray=date_order_list,
        )
        fig_sel_p.update_yaxes(
            title_text='선택구간 누적손익 (원)', tickformat=',.0f'
        )

        grp_agg_g2 = get_grp_agg(ex_g2)
        fig_period_p = go.Figure()
        for grp in groups:
          sub = grp_agg_g2[grp_agg_g2[group_col] == grp].dropna(
              subset=['주기별 평가손익']
          )
          if group_col in ['item_name', 'category4']:
            sub = sub[sub['총평가금액'] > 0]
          fig_period_p.add_trace(
              go.Bar(
                  x=sub['Chart_Date'],
                  y=sub['주기별 평가손익'],
                  name=get_chart_group_label(grp),
                  meta=create_item_detail_meta(
                      group_col, grp, 'period_profit', ex_g2
                  ),
              )
          )

        leg_cfg_g2, show_g2, margin_g2 = build_legend_config(pos_g2)
        suf_g2 = ' (환차손제외)' if ex_g2 else ''
        fig_period_p.update_layout(
            title=dict(
                text=(
                    f'🔹 [{prefix}] 선택 기간 주기별 평가손익 Trend (그룹형'
                    f' 세로 막대){suf_g2}'
                ),
                y=0.95,
                x=0.01,
                xanchor='left',
                yanchor='top',
                yref='container',
            ),
            barmode='group',
            hovermode='closest',
            height=500,
            margin=margin_g2,
            showlegend=show_g2,
            legend=leg_cfg_g2,
        )
        fig_period_p.update_xaxes(
            type='category',
            categoryorder='array',
            categoryarray=date_order_list,
        )
        fig_period_p.update_yaxes(title_text='손익금액 (원)', tickformat=',.0f')

        grp_agg_g3 = get_grp_agg(ex_g3)
        fig_period_ret = go.Figure()
        for grp in groups:
          sub = grp_agg_g3[grp_agg_g3[group_col] == grp].dropna(
              subset=['주기별 수익률']
          )
          if group_col in ['item_name', 'category4']:
            sub = sub[sub['총평가금액'] > 0]
          fig_period_ret.add_trace(
              go.Bar(
                  x=sub['Chart_Date'],
                  y=sub['주기별 수익률'],
                  name=get_chart_group_label(grp),
                  meta=create_item_detail_meta(
                      group_col, grp, 'period_return', ex_g3
                  ),
                  hovertemplate='%{y:.2f}%',
              )
          )

        for bm_name, bm_df in bm_calc_dict.items():
          bm_df['dt_temp'] = pd.to_datetime(bm_df['Date_str'])
          bm_df = bm_df.sort_values('dt_temp', ascending=True).reset_index(
              drop=True
          )
          bm_df['Chart_Date'] = bm_df['dt_temp'].dt.strftime('%Y-%m-%d')
          bm_df.drop(columns=['dt_temp'], inplace=True)
          sub_bm = bm_df.dropna(subset=['주기별 수익률'])
          fig_period_ret.add_trace(
              go.Bar(
                  x=sub_bm['Chart_Date'],
                  y=sub_bm['주기별 수익률'],
                  name=f'📌 {bm_name}',
                  hovertemplate='%{y:.2f}%',
              )
          )

        leg_cfg_g3, show_g3, margin_g3 = build_legend_config(pos_g3)
        suf_g3 = ' (환차손제외)' if ex_g3 else ''
        fig_period_ret.update_layout(
            title=dict(
                text=(
                    f'🔹 [{prefix}] 선택기간 주기별 수익률 Trend (그룹형'
                    f' 세로 막대,'
                    f' 벤치마크 포함){suf_g3}'
                ),
                y=0.95,
                x=0.01,
                xanchor='left',
                yanchor='top',
                yref='container',
            ),
            barmode='group',
            hovermode='closest',
            height=500,
            margin=margin_g3,
            showlegend=show_g3,
            legend=leg_cfg_g3,
        )
        fig_period_ret.update_xaxes(
            type='category',
            categoryorder='array',
            categoryarray=date_order_list,
        )
        fig_period_ret.update_yaxes(
            title_text='주기별 수익률 (%)',
            tickformat=',.2f',
            ticksuffix='%',
            zeroline=True,
        )

        grp_agg_g4 = get_grp_agg(ex_g4)
        fig_cum_ret = make_subplots(specs=[[{'secondary_y': True}]])
        for grp in groups:
          sub = grp_agg_g4[grp_agg_g4[group_col] == grp]
          fig_cum_ret.add_trace(
              go.Bar(
                  x=sub['Chart_Date'],
                  y=sub['선택구간 누적손익'],
                  name=f'[손익] {get_chart_group_label(grp)}',
                  opacity=0.7,
                  meta=create_item_detail_meta(
                      group_col, grp, 'cumulative_profit', ex_g4
                  ),
                  hovertemplate='%{y:,.0f} 원',
              ),
              secondary_y=True,
          )

        for grp in groups:
          sub = grp_agg_g4[grp_agg_g4[group_col] == grp]
          fig_cum_ret.add_trace(
              go.Scatter(
                  x=sub['Chart_Date'],
                  y=sub['선택기간 누적 수익률'],
                  name=f'[수익률] {get_chart_group_label(grp)}',
                  mode='lines+markers',
                  meta=create_item_detail_meta(
                      group_col, grp, 'cumulative_return', ex_g4
                  ),
                  hovertemplate='%{y:.2f}%',
              ),
              secondary_y=False,
          )

        for bm_name, bm_df in bm_calc_dict.items():
          bm_df['dt_temp'] = pd.to_datetime(bm_df['Date_str'])
          bm_df = bm_df.sort_values('dt_temp', ascending=True).reset_index(
              drop=True
          )
          bm_df['Chart_Date'] = bm_df['dt_temp'].dt.strftime('%Y-%m-%d')
          bm_df.drop(columns=['dt_temp'], inplace=True)
          fig_cum_ret.add_trace(
              go.Scatter(
                  x=bm_df['Chart_Date'],
                  y=bm_df['기간 누적 수익률'],
                  mode='lines',
                  name=f'📌 {bm_name}',
                  line=bm_styles.get(bm_name, dict(dash='dot')),
                  hovertemplate='%{y:.2f}%',
              ),
              secondary_y=False,
          )

        leg_cfg_g4, show_g4, margin_g4 = build_legend_config(pos_g4)
        suf_g4 = ' (환차손제외)' if ex_g4 else ''
        fig_cum_ret.update_layout(
            title=dict(
                text=(
                    f'🔹 [{prefix}] 선택기간 누적 수익률 Trend (좌축) &'
                    f' 선택기간 누적평가 손익 (우측 보조축 그룹 막대){suf_g4}'
                ),
                y=0.95,
                x=0.01,
                xanchor='left',
                yanchor='top',
                yref='container',
            ),
            barmode='group',
            hovermode='closest',
            height=500,
            margin=margin_g4,
            showlegend=show_g4,
            legend=leg_cfg_g4,
        )
        fig_cum_ret.update_xaxes(
            type='category',
            categoryorder='array',
            categoryarray=date_order_list,
        )
        fig_cum_ret.update_yaxes(
            title_text='누적 수익률 (%)',
            tickformat=',.2f',
            ticksuffix='%',
            zeroline=True,
            secondary_y=False,
        )
        fig_cum_ret.update_yaxes(
            title_text='선택기간 누적평가 손익 (원)',
            tickformat=',.0f',
            secondary_y=True,
        )

        if num_cols == 1:
          render_resizable_plotly_chart(
              fig_sel_p, key=f'trend_grp_sel_p_{prefix}'
          )
          render_resizable_plotly_chart(
              fig_period_p, key=f'trend_grp_period_p_{prefix}'
          )
          render_resizable_plotly_chart(
              fig_period_ret, key=f'trend_grp_period_ret_{prefix}'
          )
          render_resizable_plotly_chart(
              fig_cum_ret, key=f'trend_grp_cum_ret_{prefix}'
          )
        elif num_cols == 2:
          col1, col2 = st.columns(2)
          with col1:
            render_resizable_plotly_chart(
                fig_sel_p, key=f'trend_grp_sel_p_{prefix}'
            )
          with col2:
            render_resizable_plotly_chart(
                fig_period_p, key=f'trend_grp_period_p_{prefix}'
            )
          col3, col4 = st.columns(2)
          with col3:
            render_resizable_plotly_chart(
                fig_period_ret, key=f'trend_grp_period_ret_{prefix}'
            )
          with col4:
            render_resizable_plotly_chart(
                fig_cum_ret, key=f'trend_grp_cum_ret_{prefix}'
            )
        else:
          col1, col2, col3 = st.columns(3)
          with col1:
            render_resizable_plotly_chart(
                fig_sel_p, key=f'trend_grp_sel_p_{prefix}'
            )
          with col2:
            render_resizable_plotly_chart(
                fig_period_p, key=f'trend_grp_period_p_{prefix}'
            )
          with col3:
            render_resizable_plotly_chart(
                fig_period_ret, key=f'trend_grp_period_ret_{prefix}'
            )
          render_resizable_plotly_chart(
              fig_cum_ret, key=f'trend_grp_cum_ret_{prefix}'
          )

        if menu != '트렌드 리포트' and group_col in [
            'account_num',
            'account_type',
            'category1',
            'category2',
            'category4',
        ]:
          st.write('---')
          st.markdown(f'### 📊 [{prefix}] 선택 기준 일자별 총 평가 금액 항목별 분석 (총 3개 개별 분석)')

          c_s_ctrl, _ = st.columns([3, 3])
          with c_s_ctrl:
            stack_layout_opt = st.radio(
                f'🖥️ [{prefix}] 분석 차트 Layout 선택',
                options=['1열 (기존 세로 배치)', '2열 (좌우 2개 분할 배치)'],
                horizontal=True,
                key=f'stack_layout_{prefix}',
            )

          all_filter_items = sorted(raw_df[group_col].dropna().unique().tolist())
          if group_col == 'category4':
            target_group_options = [
                'category1별',
                'category4별',
                '보유 항목별',
                '계좌별',
                'whose별',
                '계좌유형별',
            ]
          elif group_col == 'category1':
            target_group_options = [
                'category1별',
                'category2별',
                'category4별',
                '보유 항목별',
                '계좌별',
                'whose별',
                '계좌유형별',
            ]
          else:
            target_group_options = [
                'category1별',
                'category4별',
                '보유 항목별',
            ]
          target_group_columns = {
              'category1별': 'category1',
              'category4별': 'category4',
              'category2별': 'category2',
              '보유 항목별': 'item_name',
              '계좌별': 'account_num',
              'whose별': 'whose',
              '계좌유형별': 'account_type',
          }

          # -------------------------------------------------------------------
          # 헬퍼 함수: 개별 차트 생성 및 렌더링 (막대 vs 꺾은선 지원)
          # -------------------------------------------------------------------
          def render_stacked_bar_chart(chart_idx):
            st.markdown(f'##### 📌 차트 #{chart_idx}')
            if '2열' in stack_layout_opt:
              c_sub1, c_sub2 = st.columns([1.2, 0.8])
              with c_sub1:
                selected_filter_items = st.multiselect(
                    f'특정 {prefix} 선택 (#{chart_idx})',
                    options=all_filter_items,
                    default=all_filter_items,
                    key=f'sub_filter_{prefix}_{chart_idx}',
                )
              with c_sub2:
                target_group_opt = st.radio(
                    f'분류 기준 선택 (#{chart_idx})',
                    options=target_group_options,
                    horizontal=True,
                    key=f'sub_group_opt_{prefix}_{chart_idx}',
                )
              
              c_sub3, c_sub4 = st.columns(2)
              with c_sub3:
                chart_type_opt = st.radio(
                    f'차트 유형 선택 (#{chart_idx})',
                    options=['누적 세로 막대', '꺾은선 그래프'],
                    horizontal=True,
                    key=f'sub_chart_type_{prefix}_{chart_idx}',
                )
              with c_sub4:
                pos_sub_stack = st.selectbox(
                    f'📌 범례 배치 (#{chart_idx})',
                    options=leg_pos_options,
                    index=get_chart_legend_idx(
                        f'pos_sub_stack_{prefix}_{chart_idx}',
                        global_legend_pos,
                        leg_pos_options,
                    ),
                    key=f'pos_sub_stack_{prefix}_{chart_idx}',
                )
            else:
              c_sub1, c_sub2, c_sub3, c_sub4 = st.columns([2, 1.8, 1.8, 1.6])
              with c_sub1:
                selected_filter_items = st.multiselect(
                    f'특정 {prefix} 선택 (#{chart_idx})',
                    options=all_filter_items,
                    default=all_filter_items,
                    key=f'sub_filter_{prefix}_{chart_idx}',
                )
              with c_sub2:
                target_group_opt = st.radio(
                    f'분류 기준 선택 (#{chart_idx})',
                    options=target_group_options,
                    horizontal=True,
                    key=f'sub_group_opt_{prefix}_{chart_idx}',
                )
              with c_sub3:
                chart_type_opt = st.radio(
                    f'차트 유형 선택 (#{chart_idx})',
                    options=['누적 세로 막대', '꺾은선 그래프'],
                    horizontal=True,
                    key=f'sub_chart_type_{prefix}_{chart_idx}',
                )
              with c_sub4:
                pos_sub_stack = st.selectbox(
                    f'📌 범례 배치 (#{chart_idx})',
                    options=leg_pos_options,
                    index=get_chart_legend_idx(
                        f'pos_sub_stack_{prefix}_{chart_idx}',
                        global_legend_pos,
                        leg_pos_options,
                    ),
                    key=f'pos_sub_stack_{prefix}_{chart_idx}',
                )

            target_col = target_group_columns[target_group_opt]

            if selected_filter_items:
              sub_raw = raw_df[raw_df[group_col].isin(selected_filter_items)].copy()
              sub_agg = sub_raw.groupby(['Date', target_col])['총평가금액'].sum().reset_index()

              sub_agg['dt_temp'] = pd.to_datetime(sub_agg['Date'])
              sub_agg = sub_agg.sort_values('dt_temp').reset_index(drop=True)
              sub_agg['Chart_Date'] = sub_agg['dt_temp'].dt.strftime('%Y-%m-%d')
              date_order = sorted(sub_agg['Chart_Date'].unique().tolist())

              fig_sub_stack = go.Figure()
              latest_sub_raw = sub_raw[
                  sub_raw['Date'] == sub_raw['Date'].max()
              ]
              cat_list, current_sub_groups = (
                  order_groups_by_current_value(
                      latest_sub_raw,
                      target_col,
                      sub_agg[target_col].unique().tolist(),
                  )
              )
              
              if chart_type_opt == '누적 세로 막대':
                for cat in cat_list:
                  c_df = sub_agg[sub_agg[target_col] == cat]
                  fig_sub_stack.add_trace(
                      go.Bar(
                          x=c_df['Chart_Date'],
                          y=c_df['총평가금액'],
                          name=format_holding_group_label(
                              cat, target_col, current_sub_groups
                          ),
                          hovertemplate='%{y:,.0f} 원'
                      )
                  )
                b_mode = 'stack'
              else:
                for cat in cat_list:
                  c_df = sub_agg[sub_agg[target_col] == cat]
                  fig_sub_stack.add_trace(
                      go.Scatter(
                          x=c_df['Chart_Date'],
                          y=c_df['총평가금액'],
                          name=format_holding_group_label(
                              cat, target_col, current_sub_groups
                          ),
                          mode='lines+markers',
                          hovertemplate='%{y:,.0f} 원'
                      )
                  )
                b_mode = None

              leg_cfg_sub, show_sub, margin_sub = build_legend_config(pos_sub_stack)
              
              chart_title_type = "누적 막대" if chart_type_opt == '누적 세로 막대' else "꺾은선"
              fig_sub_stack.update_layout(
                  title=dict(
                      text=f'🔹 #{chart_idx} 선택된 {prefix}의 일자별 총 평가 금액 ({target_group_opt} 기준 {chart_title_type})',
                      y=0.95, x=0.01, xanchor='left', yanchor='top', yref='container'
                  ),
                  barmode=b_mode,
                  hovermode='closest',
                  height=500,
                  margin=margin_sub,
                  showlegend=show_sub,
                  legend=leg_cfg_sub
              )
              fig_sub_stack.update_xaxes(type='category', categoryorder='array', categoryarray=date_order)
              fig_sub_stack.update_yaxes(title_text='총 평가금액 (원)', tickformat=',.0f')

              render_resizable_plotly_chart(fig_sub_stack, key=f'fig_sub_stack_{prefix}_{chart_idx}')
            else:
              st.info(f'분석할 {prefix}을 1개 이상 선택해 주세요.')

          # 분석 차트 3개 배치 (1열 vs 2열)
          if '2열' in stack_layout_opt:
            col_sb1, col_sb2 = st.columns(2)
            with col_sb1:
              render_stacked_bar_chart(1)
            with col_sb2:
              render_stacked_bar_chart(2)
            st.write('---')
            col_sb3, _ = st.columns(2)
            with col_sb3:
              render_stacked_bar_chart(3)
          else:
            for idx in range(1, 4):
              render_stacked_bar_chart(idx)
              if idx < 3:
                st.write('---')

      def render_total_whose_charts(raw_df):
        st.markdown('### 📊 [전체 합산 - WHOSE별 분석]')
        if raw_df['whose'].isin(['BJ', 'SH']).any():
          st.caption(
              '선택구간 누적손익은 조회 구간 첫 평가액 대비 증감입니다. '
              '연간 수익은 조회 종료일 직전 연도 12월 31일 평가액을 기준으로 '
              '입출금을 반영합니다. 2026년 조회에서는 BJ만 연간 지표를 표시하며, '
              'SH 계좌는 기준일 이전 평가 이력이 없으면 계산되지 않습니다. '
              '환차손 제외 연간 수익은 고정환율 기준 추정치입니다.'
          )

        def get_whose_agg(use_ex_fx):
          df_curr = raw_df.copy()
          use_bj_ex_fx = use_ex_fx
          bj_period_col = (
              '계좌기준_주기손익_ex_fx'
              if use_bj_ex_fx else '계좌기준_주기손익'
          )
          bj_cumulative_col = (
              '계좌기준_누적손익_ex_fx'
              if use_bj_ex_fx else '계좌기준_누적손익'
          )
          bj_period_base_col = (
              '계좌기준_주기기준액_ex_fx'
              if use_bj_ex_fx else '계좌기준_주기기준액'
          )
          bj_cumulative_base_col = (
              '계좌기준_누적기준액_ex_fx'
              if use_bj_ex_fx else '계좌기준_누적기준액'
          )
          if use_ex_fx and '원금_ex_fx' in df_curr.columns:
            df_curr['원금'] = df_curr['원금_ex_fx']
            df_curr['평가손익'] = df_curr['평가손익_ex_fx']
            df_curr['총평가금액'] = df_curr['총평가금액_ex_fx']
            if (
                use_bj_ex_fx
                and '총평가금액_bj_ex_fx' in df_curr.columns
            ):
              bj_mask = df_curr['whose'] == 'BJ'
              df_curr.loc[bj_mask, '총평가금액'] = df_curr.loc[
                  bj_mask, '총평가금액_bj_ex_fx'
              ]

          grp_agg = (
              df_curr.groupby(['Date', 'whose'])[
                  ['원금', '평가손익', '총평가금액']
              ]
              .sum()
              .reset_index()
          )
          grp_agg['dt_temp'] = pd.to_datetime(grp_agg['Date'])
          grp_agg = grp_agg.sort_values(
              ['whose', 'dt_temp'], ascending=True
          ).reset_index(drop=True)
          grp_agg['Chart_Date'] = grp_agg['dt_temp'].dt.strftime('%Y-%m-%d')
          grp_agg.drop(columns=['dt_temp'], inplace=True)

          grp_agg['주기별 평가손익'] = grp_agg.groupby('whose')[
              '총평가금액'
          ].diff()
          
          first_eval_val = grp_agg.groupby('whose')['총평가금액'].transform('first')
          grp_agg['선택구간 누적손익'] = grp_agg['총평가금액'] - first_eval_val

          # SH 계좌는 계좌 기준 성과 컬럼에 이미 입출금 차감 결과가 있다.
          # 항목별 원본 손익을 WHOSE 단위로 다시 더하면 입금이 손익에 섞이므로,
          # 계좌별 중복을 제거한 조정 성과를 SH 합산에도 사용한다.
          sh_account_rows = df_curr[df_curr['whose'] != 'BJ'].drop_duplicates(
              ['Date', 'account_num']
          )
          sh_metrics = (
              sh_account_rows.groupby(['Date', 'whose'])[
                  [
                      '계좌기준_주기손익',
                      'BJ 선택구간_누적손익',
                      'BJ 선택구간_기준액',
                      '계좌기준_주기기준액',
                  ]
              ]
              .agg(lambda values: values.sum(min_count=1))
              .reset_index()
          )
          grp_agg = grp_agg.merge(
              sh_metrics,
              on=['Date', 'whose'],
              how='left',
              suffixes=('', '_sh_adjusted'),
          )
          sh_mask = grp_agg['whose'] != 'BJ'
          grp_agg.loc[sh_mask, '주기별 평가손익'] = grp_agg.loc[
              sh_mask, '계좌기준_주기손익'
          ].where(
              grp_agg.loc[sh_mask, '계좌기준_주기손익'].notna(),
              grp_agg.loc[sh_mask, '주기별 평가손익'],
          )
          grp_agg.loc[sh_mask, '선택구간 누적손익'] = grp_agg.loc[
              sh_mask, 'BJ 선택구간_누적손익'
          ].where(
              grp_agg.loc[sh_mask, 'BJ 선택구간_누적손익'].notna(),
              grp_agg.loc[sh_mask, '선택구간 누적손익'],
          )
          grp_agg.loc[sh_mask, 'sh_adjusted_period_base'] = grp_agg.loc[
              sh_mask, '계좌기준_주기기준액'
          ]

          annual_account_rows = df_curr.drop_duplicates(
              ['Date', 'account_num']
          )
          annual_metrics = (
              annual_account_rows.groupby(['Date', 'whose'])[
                  [bj_cumulative_col, bj_cumulative_base_col]
              ]
              .agg(lambda values: values.sum(min_count=1))
              .reset_index()
              .rename(columns={
                  bj_cumulative_col: '연간 누적손익',
                  bj_cumulative_base_col: '연간 누적기준액',
              })
          )
          grp_agg = grp_agg.merge(
              annual_metrics, on=['Date', 'whose'], how='left'
          )
          grp_agg['연간 수익률'] = np.where(
              grp_agg['연간 누적기준액'] > 0,
              grp_agg['연간 누적손익']
              / grp_agg['연간 누적기준액'] * 100,
              np.nan,
          )

          grp_agg['수익률'] = np.where(
              grp_agg['원금'] > 0, (grp_agg['평가손익'] / grp_agg['원금']) * 100, 0
          )
          
          grp_agg['prev_eval'] = grp_agg.groupby('whose')['총평가금액'].shift(1)
          grp_agg['prev_principal'] = grp_agg.groupby('whose')['원금'].shift(1)
          grp_agg['period_cash_flow'] = grp_agg['원금'] - grp_agg['prev_principal']
          grp_agg['period_start_base'] = grp_agg['prev_eval'].fillna(grp_agg['총평가금액']) + grp_agg['period_cash_flow'].fillna(0)
          
          grp_agg['주기별 수익률'] = np.where(
              grp_agg['period_start_base'] > 0,
              (grp_agg['주기별 평가손익'] / grp_agg['period_start_base']) * 100,
              0
          )
          grp_agg.loc[sh_mask, '주기별 수익률'] = np.where(
              grp_agg.loc[sh_mask, 'sh_adjusted_period_base'] > 0,
              grp_agg.loc[sh_mask, '주기별 평가손익']
              / grp_agg.loc[sh_mask, 'sh_adjusted_period_base'] * 100,
              np.nan,
          )
          grp_agg['합산기준액'] = grp_agg['period_start_base']
          grp_agg.loc[sh_mask, '합산기준액'] = grp_agg.loc[
              sh_mask, 'sh_adjusted_period_base'
          ]
          
          grp_agg['growth_factor'] = 1 + (grp_agg['주기별 수익률'].fillna(0) / 100)
          grp_agg['누적_성장지수'] = grp_agg.groupby('whose')['growth_factor'].cumprod()
          grp_agg['구간별 누적수익률'] = (grp_agg['누적_성장지수'] - 1) * 100

          df_curr = ensure_bj_selection_metrics(
              df_curr, bj_cumulative_col, start_date
          )
          bj_rows = df_curr[
              (df_curr['whose'] == 'BJ')
              & df_curr[bj_cumulative_col].notna()
          ].drop_duplicates(['Date', 'account_num'])
          bj_agg = (
              bj_rows.groupby('Date')[
                  [bj_period_col, bj_cumulative_col, bj_period_base_col,
                   bj_cumulative_base_col]
                  ]
              .agg({
                  bj_period_col: lambda values: values.sum(min_count=1),
                  bj_cumulative_col: lambda values: values.sum(min_count=1),
                  bj_period_base_col: lambda values: values.sum(min_count=1),
                  bj_cumulative_base_col: lambda values: values.sum(min_count=1),
              })
              .rename(columns={
                  bj_period_col: 'bj_period_profit',
                  bj_cumulative_col: 'bj_cumulative_profit',
                  bj_period_base_col: 'bj_period_base',
                  bj_cumulative_base_col: 'bj_base',
              })
          )
          bj_selection_metrics = (
              bj_rows.groupby('Date')[
                  ['BJ 선택구간_누적손익', 'BJ 선택구간_기준액']
              ]
              .agg(lambda values: values.sum(min_count=1))
              .rename(columns={
                  'BJ 선택구간_누적손익': 'bj_selection_cumulative_profit',
                  'BJ 선택구간_기준액': 'bj_selection_base',
              })
          )
          bj_agg = bj_agg.join(bj_selection_metrics, how='left')
          bj_by_date = bj_agg.to_dict('index')
          grp_agg['bj_base'] = np.nan
          grp_agg['bj_selection_base'] = np.nan
          grp_agg.loc[grp_agg['whose'] == 'BJ', '합산기준액'] = np.nan
          for row_index, row in grp_agg[grp_agg['whose'] == 'BJ'].iterrows():
            bj_metrics = bj_by_date.get(row['Date'])
            if bj_metrics is None:
              grp_agg.at[row_index, '주기별 평가손익'] = np.nan
              grp_agg.at[row_index, '선택구간 누적손익'] = np.nan
              grp_agg.at[row_index, '주기별 수익률'] = np.nan
              grp_agg.at[row_index, '구간별 누적수익률'] = np.nan
              continue

            grp_agg.at[row_index, '주기별 평가손익'] = bj_metrics[
                'bj_period_profit'
            ]
            grp_agg.at[row_index, '합산기준액'] = bj_metrics[
                'bj_period_base'
            ]
            year_profit = bj_metrics['bj_cumulative_profit']
            selection_profit = bj_metrics['bj_selection_cumulative_profit']
            use_selection_period = (
                pd.Timestamp(start_date)
                >= pd.Timestamp(BJ_PORTFOLIO_ASSUMED_FROM)
            )
            if use_selection_period:
              interval_profit = selection_profit
              interval_base = bj_metrics['bj_selection_base']
            else:
              interval_profit = year_profit
              interval_base = bj_metrics['bj_base']
            grp_agg.at[row_index, '선택구간 누적손익'] = interval_profit
            grp_agg.at[row_index, 'bj_base'] = bj_metrics['bj_base']
            grp_agg.at[row_index, 'bj_selection_base'] = bj_metrics[
                'bj_selection_base'
            ]
            period_base = bj_metrics['bj_period_base']
            grp_agg.at[row_index, '주기별 수익률'] = (
                bj_metrics['bj_period_profit'] / period_base * 100
                if pd.notna(period_base) and period_base > 0 else np.nan
            )
            grp_agg.at[row_index, '구간별 누적수익률'] = (
                interval_profit / interval_base * 100
                if pd.notna(interval_base) and interval_base > 0 else 0
            )

          if (
              pd.Timestamp(start_date)
              >= pd.Timestamp(BJ_PORTFOLIO_ASSUMED_FROM)
          ):
            bj_mask = (
                (grp_agg['whose'] == 'BJ')
                & (
                    pd.to_datetime(grp_agg['Date'], errors='coerce')
                    > pd.Timestamp(start_date)
                )
            )
            bj_growth_factor = 1 + (
                grp_agg.loc[bj_mask, '주기별 수익률'].fillna(0) / 100
            )
            grp_agg.loc[bj_mask, '구간별 누적수익률'] = (
                bj_growth_factor.groupby(grp_agg.loc[bj_mask, 'whose'])
                .cumprod()
                .sub(1)
                .mul(100)
            )

          return grp_agg

        agg1_def = get_whose_agg(False)
        whose_list = sorted(agg1_def['whose'].unique())

        st.markdown('### 📋 [전체 합산] WHOSE별 최종 핵심지표 요약 표')
        ex_whose_summary = st.toggle('🔀 환차손 제외 결과로 보기', key=f'ex_whose_summary_total')
        show_bj_ex_fx_estimate = ex_whose_summary
        annual_profit_label = (
            '연간 수익* (원)'
            if show_bj_ex_fx_estimate
            else '연간 수익 (원)'
        )
        annual_return_label = (
            '연간 수익률* (%)'
            if show_bj_ex_fx_estimate
            else '연간 수익률 (%)'
        )
        
        agg_whose_summary = get_whose_agg(ex_whose_summary)
        history_eval_df = get_history_evaluation_values(
            st.session_state.get(
                'trend_history_eval_df', pd.DataFrame()
            ),
            use_ex_fx=ex_whose_summary,
            use_bj_fixed_fx=True,
        )
        history_whose_peaks = (
            history_eval_df.groupby(
                ['Date', 'whose'], dropna=False
            )['_history_eval']
            .sum()
            .groupby(level=1, dropna=False)
            .max()
            if not history_eval_df.empty else pd.Series(dtype=float)
        )
        history_total_peak = (
            history_eval_df.groupby('Date')['_history_eval'].sum().max()
            if not history_eval_df.empty else np.nan
        )
        report_whose_peaks = (
            agg_whose_summary.groupby(
                ['Date', 'whose'], dropna=False
            )['총평가금액']
            .sum()
            .groupby(level=1, dropna=False)
            .max()
        )
        report_total_peak = (
            agg_whose_summary.groupby('Date')['총평가금액'].sum().max()
        )
        history_whose_peaks = pd.concat(
            [
                history_whose_peaks.rename('history'),
                report_whose_peaks.rename('report'),
            ],
            axis=1,
        ).max(axis=1)
        history_total_peak = pd.Series(
            [history_total_peak, report_total_peak], dtype=float
        ).max()

        whose_summary_data = []
        total_eval_sum = 0
        total_pl_sum = 0
        total_annual_base_sum = 0

        for w in whose_list:
          sub = agg_whose_summary[agg_whose_summary['whose'] == w]
          if not sub.empty:
            final_p_loss = sub['선택구간 누적손익'].iloc[-1]
            final_eval = sub['총평가금액'].iloc[-1]
            final_ret = sub['구간별 누적수익률'].iloc[-1]
            peak_eval = history_whose_peaks.get(w, np.nan)
            drawdown_amount, drawdown_rate = calculate_drawdown(
                final_eval, peak_eval
            )
            final_annual_profit = (
                sub['연간 누적손익'].iloc[-1]
                if '연간 누적손익' in sub.columns else np.nan
            )
            final_annual_base = (
                sub['연간 누적기준액'].iloc[-1]
                if '연간 누적기준액' in sub.columns else np.nan
            )
            final_annual_return = (
                sub['연간 수익률'].iloc[-1]
                if '연간 수익률' in sub.columns else np.nan
            )

            total_eval_sum += final_eval
            total_pl_sum += final_p_loss if pd.notna(final_p_loss) else 0
            if pd.notna(final_annual_base):
              total_annual_base_sum += final_annual_base

            whose_summary_data.append({
                'WHOSE': w,
                '선택구간 누적 평가 손익 (원)': final_p_loss,
                '최종 기말 평가 금액 (원)': final_eval,
                '선택구간 누적 수익률 (%)': final_ret,
                '고점 대비 하락 금액 (원)': drawdown_amount,
                '고점 대비 하락률 (%)': drawdown_rate,
                annual_profit_label: final_annual_profit,
                annual_return_label: final_annual_return,
                '_eval': final_eval,
            })

        for row in whose_summary_data:
          row['점유율 (%)'] = (row['_eval'] / total_eval_sum * 100) if total_eval_sum > 0 else 0
          del row['_eval']

        for benchmark_label, benchmark_return in st.session_state.get(
            'trend_index_returns', {}
        ).items():
          whose_summary_data.append({
              'WHOSE': benchmark_label,
              '선택구간 누적 평가 손익 (원)': np.nan,
              '최종 기말 평가 금액 (원)': np.nan,
              '점유율 (%)': np.nan,
              '선택구간 누적 수익률 (%)': benchmark_return,
              '고점 대비 하락 금액 (원)': np.nan,
              '고점 대비 하락률 (%)': st.session_state.get(
                  'trend_index_drawdown_rates', {}
              ).get(benchmark_label, np.nan),
              annual_profit_label: np.nan,
              annual_return_label: np.nan,
          })

        total_ret = calculate_combined_cumulative_return(
            agg_whose_summary,
            start_date=start_date,
            exclude_start_date_group=('whose', 'BJ'),
        )
        total_drawdown_amount, total_drawdown_rate = calculate_drawdown(
            total_eval_sum, history_total_peak
        )
        annual_profit_values = [
            row[annual_profit_label]
            for row in whose_summary_data
            if pd.notna(row[annual_profit_label])
        ]
        total_annual_profit = (
            sum(annual_profit_values)
            if annual_profit_values else np.nan
        )
        total_annual_return = (
            total_annual_profit / total_annual_base_sum * 100
            if pd.notna(total_annual_profit) and total_annual_base_sum > 0
            else np.nan
        )
        whose_summary_data.append({
            'WHOSE': '전체 합산',
            '선택구간 누적 평가 손익 (원)': total_pl_sum,
            '최종 기말 평가 금액 (원)': total_eval_sum,
            '선택구간 누적 수익률 (%)': total_ret,
            '고점 대비 하락 금액 (원)': total_drawdown_amount,
            '고점 대비 하락률 (%)': total_drawdown_rate,
            annual_profit_label: total_annual_profit,
            annual_return_label: total_annual_return,
            '점유율 (%)': 100.0 if total_eval_sum > 0 else 0.0,
        })

        whose_summary_df = pd.DataFrame(whose_summary_data)
        cols_w = [
            'WHOSE',
            '선택구간 누적 평가 손익 (원)',
            '최종 기말 평가 금액 (원)',
            '점유율 (%)',
            '선택구간 누적 수익률 (%)',
            '고점 대비 하락 금액 (원)',
            '고점 대비 하락률 (%)',
            annual_profit_label,
            annual_return_label,
        ]
        whose_summary_df = whose_summary_df[[c for c in cols_w if c in whose_summary_df.columns]]

        whose_summary_table, whose_column_config = style_trend_report_table(
            whose_summary_df
        )
        st.caption(
            '합산 수익률은 기간별 수익손익과 기준액을 합산해 복리 계산합니다. '
            '고점대비 하락은 WHOSE별 및 전체 합산 행에 표시하며, 저장된 기간의 최고 '
            '일별 평가액과 종료일 평가액을 입출금 보정 없이 비교합니다.'
        )
        st.dataframe(
            whose_summary_table,
            column_config=whose_column_config,
            use_container_width=True,
            hide_index=True,
        )
        st.write('---')

        st.markdown('##### ⚙️ [전체 합산] 차트별 범주 및 환율 옵션 설정')

        cb_w1, cb_w2, cb_w3, cb_w4 = st.columns(4)
        leg_pos_options = ['하단 배치', '우측 배치', '숨김']

        with cb_w1:
          pos_w1 = st.selectbox(
              '1. 전체 자산 평가 금액',
              leg_pos_options,
              index=get_chart_legend_idx('pos_w1_total', global_legend_pos, leg_pos_options),
              key='pos_w1_total',
          )
          ex_w1 = st.toggle('🔀 환차손제외 (1번)', key='ex_w1_total')
        with cb_w2:
          pos_w2 = st.selectbox(
              '2. 구간 손익 금액 추이',
              leg_pos_options,
              index=get_chart_legend_idx('pos_w2_total', global_legend_pos, leg_pos_options),
              key='pos_w2_total',
          )
          ex_w2 = st.toggle('🔀 환차손제외 (2번)', key='ex_w2_total')
        with cb_w3:
          pos_w3 = st.selectbox(
              '3-1. 구간 누적수익률',
              leg_pos_options,
              index=get_chart_legend_idx('pos_w3_total', global_legend_pos, leg_pos_options),
              key='pos_w3_total',
          )
          ex_w3 = st.toggle('🔀 환차손제외 (3-1번)', key='ex_w3_total')
        with cb_w4:
          pos_w4 = st.selectbox(
              '3-2. 주기별 수익률',
              leg_pos_options,
              index=get_chart_legend_idx('pos_w4_total', global_legend_pos, leg_pos_options),
              key='pos_w4_total',
          )
          ex_w4 = st.toggle('🔀 환차손제외 (3-2번)', key='ex_w4_total')

        agg1 = get_whose_agg(ex_w1)
        total_per_date1 = (
            agg1.groupby('Chart_Date')['총평가금액'].sum().reset_index()
        )
        date_order_list = sorted(agg1['Chart_Date'].unique().tolist())
        colors = {'BJ': '#2b5c8f', 'SH': '#ff7f0e'}

        fig1 = make_subplots(specs=[[{'secondary_y': True}]])
        for w in whose_list:
          sub = agg1[agg1['whose'] == w]
          fig1.add_trace(
              go.Bar(
                  x=sub['Chart_Date'],
                  y=sub['총평가금액'],
                  name=f'총평가금액 ({w})',
                  marker_color=colors.get(w, '#1f77b4'),
              ),
              secondary_y=False,
          )
        fig1.add_trace(
            go.Scatter(
                x=total_per_date1['Chart_Date'],
                y=total_per_date1['총평가금액'],
                name='전체 합산 총평가금액',
                mode='lines+markers+text',
                line=dict(color='#ff9900', width=3),
                marker=dict(size=6),
                text=[f'{v:,.0f}' for v in total_per_date1['총평가금액']],
                textposition='top center',
            ),
            secondary_y=True,
        )
        leg_cfg_w1, show_w1, margin_w1 = build_legend_config(pos_w1)
        suf_w1 = ' (환차손제외)' if ex_w1 else ''
        fig1.update_layout(
            title=dict(
                text=(
                    f'1. [전체 자산 평가 금액] WHOSE별 묶은 세로 막대 (주축) & 전체 합산'
                    f' 꺾은선 (보조축){suf_w1}'
                ),
                y=0.95,
                x=0.01,
                xanchor='left',
                yanchor='top',
                yref='container',
            ),
            barmode='group',
            hovermode='closest',
            height=500,
            margin=margin_w1,
            showlegend=show_w1,
            legend=leg_cfg_w1,
        )
        fig1.update_xaxes(
            type='category',
            categoryorder='array',
            categoryarray=date_order_list,
        )
        fig1.update_yaxes(
            title_text='개별 평가금액 (원)', tickformat=',.0f', secondary_y=False
        )
        fig1.update_yaxes(
            title_text='전체 합산 평가금액 (원)', tickformat=',.0f', secondary_y=True
        )

        agg2 = get_whose_agg(ex_w2)
        fig2 = make_subplots(specs=[[{'secondary_y': True}]])
        for w in whose_list:
          sub = agg2[agg2['whose'] == w].dropna(subset=['주기별 평가손익'])
          fig2.add_trace(
              go.Bar(
                  x=sub['Chart_Date'],
                  y=sub['주기별 평가손익'],
                  name=f'주기별 평가손익 ({w})',
                  meta=create_item_detail_meta(
                      'whose', w, 'period_profit', ex_w2
                  ),
              ),
              secondary_y=False,
          )
        for w in whose_list:
          sub = agg2[agg2['whose'] == w]
          fig2.add_trace(
              go.Scatter(
                  x=sub['Chart_Date'],
                  y=sub['선택구간 누적손익'],
                  name=f'선택구간 누적손익 ({w})',
                  mode='lines+markers',
                  meta=create_item_detail_meta(
                      'whose', w, 'cumulative_profit', ex_w2
                  ),
              ),
              secondary_y=True,
          )
        leg_cfg_w2, show_w2, margin_w2 = build_legend_config(pos_w2)
        suf_w2 = ' (환차손제외)' if ex_w2 else ''
        fig2.update_layout(
            title=dict(
                text=(
                    f'2. [전체합산] 구간 손익 금액 추이 (WHOSE 기준'
                    f' 분리, 그룹형 세로 막대){suf_w2}'
                ),
                y=0.95,
                x=0.01,
                xanchor='left',
                yanchor='top',
                yref='container',
            ),
            barmode='group',
            hovermode='closest',
            height=500,
            margin=margin_w2,
            showlegend=show_w2,
            legend=leg_cfg_w2,
        )
        fig2.update_xaxes(
            type='category',
            categoryorder='array',
            categoryarray=date_order_list,
        )
        fig2.update_yaxes(
            title_text='주기별 평가손익 (원)',
            tickformat=',.0f',
            secondary_y=False,
        )
        fig2.update_yaxes(
            title_text='선택구간 누적손익 (원)',
            tickformat=',.0f',
            secondary_y=True,
        )

        total_profit_by_date = (
            agg2.groupby('Chart_Date')[
                ['주기별 평가손익', '선택구간 누적손익']
            ]
            .agg(lambda values: values.sum(min_count=1))
            .reset_index()
        )
        fig2_total = make_subplots(specs=[[{'secondary_y': True}]])
        fig2_total.add_trace(
            go.Bar(
                x=total_profit_by_date['Chart_Date'],
                y=total_profit_by_date['주기별 평가손익'],
                name='전체 주기별 평가손익',
                marker_color='#2b5c8f',
            ),
            secondary_y=False,
        )
        fig2_total.add_trace(
            go.Scatter(
                x=total_profit_by_date['Chart_Date'],
                y=total_profit_by_date['선택구간 누적손익'],
                name='전체 선택구간 누적손익',
                mode='lines+markers',
                line=dict(color='#ff7f0e', width=3),
            ),
            secondary_y=True,
        )
        fig2_total.update_layout(
            title=dict(
                text=(
                    '2-1. [전체 합산] 주기별 평가손익 및 선택구간 '
                    f'누적 평가손익 (WHOSE 통합){suf_w2}'
                ),
                y=0.95,
                x=0.01,
                xanchor='left',
                yanchor='top',
                yref='container',
            ),
            barmode='group',
            hovermode='closest',
            height=500,
            margin=margin_w2,
            showlegend=show_w2,
            legend=leg_cfg_w2,
        )
        fig2_total.update_xaxes(
            type='category',
            categoryorder='array',
            categoryarray=date_order_list,
        )
        fig2_total.update_yaxes(
            title_text='전체 주기별 평가손익 (원)',
            tickformat=',.0f',
            secondary_y=False,
        )
        fig2_total.update_yaxes(
            title_text='전체 선택구간 누적손익 (원)',
            tickformat=',.0f',
            secondary_y=True,
        )

        agg3a = get_whose_agg(ex_w3)
        fig3a = go.Figure()
        for w in whose_list:
          sub = agg3a[agg3a['whose'] == w]
          fig3a.add_trace(
              go.Scatter(
                  x=sub['Chart_Date'],
                  y=sub['구간별 누적수익률'],
                  name=f'구간별 누적수익률 (%) ({w})',
                  mode='lines+markers',
                  hovertemplate='%{y:.2f}%',
                  meta=create_item_detail_meta(
                      'whose', w, 'cumulative_return', ex_w3
                  ),
              )
          )
        for bm_name, bm_df in bm_calc_dict.items():
          bm_df['dt_temp'] = pd.to_datetime(bm_df['Date_str'])
          bm_df = bm_df.sort_values('dt_temp', ascending=True).reset_index(
              drop=True
          )
          bm_df['Chart_Date'] = bm_df['dt_temp'].dt.strftime('%Y-%m-%d')
          bm_df.drop(columns=['dt_temp'], inplace=True)
          fig3a.add_trace(
              go.Scatter(
                  x=bm_df['Chart_Date'],
                  y=bm_df['기간 누적 수익률'],
                  mode='lines',
                  name=f'📌 {bm_name}',
                  line=bm_styles.get(bm_name, dict(dash='dot')),
                  hovertemplate='%{y:.2f}%',
              )
          )
        leg_cfg_w3, show_w3, margin_w3 = build_legend_config(pos_w3)
        suf_w3 = ' (환차손제외)' if ex_w3 else ''
        fig3a.update_layout(
            title=dict(
                text=(
                    f'3-1. [전체합산] 구간 누적수익률 추이 (WHOSE 기준'
                    f' 분리){suf_w3}'
                ),
                y=0.95,
                x=0.01,
                xanchor='left',
                yanchor='top',
                yref='container',
            ),
            hovermode='closest',
            height=500,
            margin=margin_w3,
            showlegend=show_w3,
            legend=leg_cfg_w3,
        )
        fig3a.update_xaxes(
            type='category',
            categoryorder='array',
            categoryarray=date_order_list,
        )
        fig3a.update_yaxes(
            title_text='수익률 (%)',
            tickformat=',.2f',
            ticksuffix='%',
            zeroline=True,
        )

        agg3b = get_whose_agg(ex_w4)
        fig3b = go.Figure()
        for w in whose_list:
          sub = agg3b[agg3b['whose'] == w].dropna(subset=['주기별 수익률'])
          fig3b.add_trace(
              go.Bar(
                  x=sub['Chart_Date'],
                  y=sub['주기별 수익률'],
                  name=f'주기별 수익률 (%) ({w})',
                  hovertemplate='%{y:.2f}%',
                  meta=create_item_detail_meta(
                      'whose', w, 'period_return', ex_w4
                  ),
              )
          )
        for bm_name, bm_df in bm_calc_dict.items():
          bm_df['dt_temp'] = pd.to_datetime(bm_df['Date_str'])
          bm_df = bm_df.sort_values('dt_temp', ascending=True).reset_index(
              drop=True
          )
          bm_df['Chart_Date'] = bm_df['dt_temp'].dt.strftime('%Y-%m-%d')
          bm_df.drop(columns=['dt_temp'], inplace=True)
          sub_bm = bm_df.dropna(subset=['주기별 수익률'])
          fig3b.add_trace(
              go.Bar(
                  x=sub_bm['Chart_Date'],
                  y=sub_bm['주기별 수익률'],
                  name=f'📌 {bm_name}',
                  hovertemplate='%{y:.2f}%',
              )
          )
        leg_cfg_w4, show_w4, margin_w4 = build_legend_config(pos_w4)
        suf_w4 = ' (환차손제외)' if ex_w4 else ''
        fig3b.update_layout(
            title=dict(
                text=(
                    f'3-2. [전체합산] 주기별 수익률 추이 (WHOSE 기준'
                    f' 그룹형 세로 막대){suf_w4}'
                ),
                y=0.95,
                x=0.01,
                xanchor='left',
                yanchor='top',
                yref='container',
            ),
            barmode='group',
            hovermode='closest',
            height=500,
            margin=margin_w4,
            showlegend=show_w4,
            legend=leg_cfg_w4,
        )
        fig3b.update_xaxes(
            type='category',
            categoryorder='array',
            categoryarray=date_order_list,
        )
        fig3b.update_yaxes(
            title_text='수익률 (%)',
            tickformat=',.2f',
            ticksuffix='%',
            zeroline=True,
        )

        if num_cols == 1:
          render_resizable_plotly_chart(fig1, key='trend_w_fig1')
          render_resizable_plotly_chart(fig2, key='trend_w_fig2')
          render_resizable_plotly_chart(
              fig2_total, key='trend_w_fig2_total'
          )
          render_resizable_plotly_chart(fig3a, key='trend_w_fig3a')
          render_resizable_plotly_chart(fig3b, key='trend_w_fig3b')
        elif num_cols == 2:
          c_a, c_b = st.columns(2)
          with c_a:
            render_resizable_plotly_chart(fig1, key='trend_w_fig1')
          with c_b:
            render_resizable_plotly_chart(fig2, key='trend_w_fig2')
          c_c, c_d = st.columns(2)
          with c_c:
            render_resizable_plotly_chart(
                fig2_total, key='trend_w_fig2_total'
            )
          with c_d:
            render_resizable_plotly_chart(fig3a, key='trend_w_fig3a')
          render_resizable_plotly_chart(fig3b, key='trend_w_fig3b')
        else:
          c_a, c_b, c_c = st.columns(3)
          with c_a:
            render_resizable_plotly_chart(fig1, key='trend_w_fig1')
          with c_b:
            render_resizable_plotly_chart(fig2, key='trend_w_fig2')
          with c_c:
            render_resizable_plotly_chart(
                fig2_total, key='trend_w_fig2_total'
            )
          c_d, c_e, _ = st.columns(3)
          with c_d:
            render_resizable_plotly_chart(fig3a, key='trend_w_fig3a')
          with c_e:
            render_resizable_plotly_chart(fig3b, key='trend_w_fig3b')

        if menu == '트렌드 리포트':
            return

        st.write('---')
        st.markdown('### 📊 [전체 합산] 일자별 총 평가 금액 항목별 분석')
        
        group_opt_map = {
            '계좌별': 'account_num',
            '증권사별': 'broker',
            '계좌유형별': 'account_type',
            'Category 1별': 'category1',
            'Category 2별': 'category2',
            'Category 4별': 'category4',
            '보유 항목별': 'item_name'
        }
        
        c_tot1, c_tot2, c_tot3 = st.columns([2.5, 2.5, 2])
        with c_tot1:
          selected_total_group = st.radio(
              '분류 항목 선택',
              options=list(group_opt_map.keys()),
              horizontal=True,
              key='total_stack_group_opt'
          )
        with c_tot2:
          total_chart_type_opt = st.radio(
              '차트 유형 선택',
              options=['누적 세로 막대', '꺾은선 그래프'],
              horizontal=True,
              key='total_stack_chart_type_opt'
          )
        with c_tot3:
          pos_total_stack = st.selectbox(
              '📌 범례(Legend) 배치',
              options=leg_pos_options,
              index=get_chart_legend_idx('pos_total_stack', global_legend_pos, leg_pos_options),
              key='pos_total_stack'
          )
        
        target_col = group_opt_map[selected_total_group]
        
        total_agg = raw_df.groupby(['Date', target_col])['총평가금액'].sum().reset_index()
        total_agg['dt_temp'] = pd.to_datetime(total_agg['Date'])
        total_agg = total_agg.sort_values('dt_temp').reset_index(drop=True)
        total_agg['Chart_Date'] = total_agg['dt_temp'].dt.strftime('%Y-%m-%d')
        date_order = sorted(total_agg['Chart_Date'].unique().tolist())

        fig_total_stack = go.Figure()
        latest_total_df = raw_df[raw_df['Date'] == raw_df['Date'].max()]
        cat_list, current_total_groups = order_groups_by_current_value(
            latest_total_df,
            target_col,
            total_agg[target_col].unique().tolist(),
        )
        
        if total_chart_type_opt == '누적 세로 막대':
          for cat in cat_list:
            c_df = total_agg[total_agg[target_col] == cat]
            fig_total_stack.add_trace(
                go.Bar(
                    x=c_df['Chart_Date'],
                    y=c_df['총평가금액'],
                    name=format_holding_group_label(
                        cat, target_col, current_total_groups
                    ),
                    hovertemplate='%{y:,.0f} 원'
                )
            )
          tot_bmode = 'stack'
        else:
          for cat in cat_list:
            c_df = total_agg[total_agg[target_col] == cat]
            fig_total_stack.add_trace(
                go.Scatter(
                    x=c_df['Chart_Date'],
                    y=c_df['총평가금액'],
                    name=format_holding_group_label(
                        cat, target_col, current_total_groups
                    ),
                    mode='lines+markers',
                    hovertemplate='%{y:,.0f} 원'
                )
            )
          tot_bmode = None

        leg_cfg_tot, show_tot, margin_tot = build_legend_config(pos_total_stack)
        tot_chart_title_type = "누적" if total_chart_type_opt == '누적 세로 막대' else "꺾은선"
        fig_total_stack.update_layout(
            title=dict(
                text=f'🔹 [전체 합산] 일자별 총 평가 금액 ({selected_total_group} 기준 {tot_chart_title_type})',
                y=0.95, x=0.01, xanchor='left', yanchor='top', yref='container'
            ),
            barmode=tot_bmode,
            hovermode='closest',
            height=500,
            margin=margin_tot,
            showlegend=show_tot,
            legend=leg_cfg_tot
        )
        fig_total_stack.update_xaxes(type='category', categoryorder='array', categoryarray=date_order)
        fig_total_stack.update_yaxes(title_text='총 평가금액 (원)', tickformat=',.0f')

        render_resizable_plotly_chart(fig_total_stack, key='fig_total_stack_chart')

      if menu == '일자별 총 평가 금액 항목별 분석':
        st.subheader('📊 일자별 총 평가 금액 항목별 분석')
        analysis_dimensions = {
            'WHOSE별': 'whose',
            '계좌유형별': 'account_type',
            '계좌별': 'account_num',
            'CATEGORY1별': 'category1',
            'CATEGORY2별': 'category2',
            'CATEGORY3별': 'category3',
            'CATEGORY4별': 'category4',
            '보유항목별': 'item_name',
        }
        default_drilldown_dimensions = {
            'whose': '계좌유형별',
            'account_type': '계좌별',
            'account_num': 'CATEGORY1별',
            'category1': 'CATEGORY2별',
            'category2': 'CATEGORY3별',
            'category3': 'CATEGORY4별',
            'category4': '보유항목별',
            'item_name': '계좌별',
        }
        drilldown_options = {
            'WHOSE별': 'whose',
            '계좌유형별': 'account_type',
            '계좌별': 'account_num',
            'CATEGORY1별': 'category1',
            'CATEGORY2별': 'category2',
            'CATEGORY3별': 'category3',
            'CATEGORY4별': 'category4',
            '보유항목별': 'item_name',
        }
        analysis_df = calc_df.copy()
        filter_options = {
            'whose': 'WHOSE',
            'account_type': '계좌유형',
            'account_num': '계좌',
            'category1': 'CATEGORY1',
            'category2': 'CATEGORY2',
            'category4': 'CATEGORY4',
            'item_name': '보유 항목',
        }
        for column in set(filter_options) | set(analysis_dimensions.values()):
          analysis_df[column] = (
              analysis_df[column].fillna('미분류').astype(str)
          )
        analysis_df['Date'] = pd.to_datetime(
            analysis_df['Date'], errors='coerce'
        ).dt.strftime('%Y-%m-%d')
        analysis_df['총평가금액'] = pd.to_numeric(
            analysis_df['총평가금액'], errors='coerce'
        ).fillna(0)

        chart_settings = st.columns([1, 2])
        with chart_settings[0]:
          chart_count = st.selectbox(
              'DISPLAY 차트 수',
              options=[1, 2, 3, 4],
              key='daily_eval_chart_count',
          )
        with chart_settings[1]:
          chart_layout = st.radio(
              '차트 배치',
              options=['좌우', '상하'],
              horizontal=True,
              key='daily_eval_chart_layout',
          )
        appearance_options = st.columns(2)
        with appearance_options[0]:
          unify_chart_y_axis = st.checkbox(
              '모든 차트 Y축 범위 통일',
              help='표시되는 차트 중 가장 큰 금액에 맞춰 모든 차트의 Y축 범위를 자동으로 맞춥니다.',
              key='daily_eval_unify_y_axis',
          )
        with appearance_options[1]:
          unify_chart_colors = st.checkbox(
              '범례 항목별 색상 통일',
              help='같은 항목은 차트 간 기본 색상을 공유합니다. 수동으로 지정한 색상은 모든 차트에 연동됩니다.',
              key='daily_eval_unify_legend_colors',
          )
        manual_y_max = 0.0
        if unify_chart_y_axis:
          manual_y_max = st.number_input(
              'Y축 최대값 직접 지정 (원, 0=자동)',
              min_value=0.0,
              value=0.0,
              step=1000000.0,
              format='%.0f',
              help='0이면 표시되는 차트 중 가장 큰 금액을 기준으로 자동 설정합니다.',
              key='daily_eval_manual_y_max',
          )

        if analysis_df.empty:
          st.info('분석할 평가 데이터가 없습니다.')
        else:
          category_names = sorted({
              str(value)
              for column in analysis_dimensions.values()
              for value in analysis_df[column].dropna().unique()
          })
          shared_color_map = {
              name: qualitative.Plotly[index % len(qualitative.Plotly)]
              for index, name in enumerate(category_names)
          }

          chart_containers = (
              st.columns(chart_count)
              if chart_layout == '좌우'
              else [st.container() for _ in range(chart_count)]
          )
          chart_figures = []
          chart_max_values = []
          for chart_index, chart_container in enumerate(
              chart_containers, start=1
          ):
            with chart_container:
              st.markdown(f'##### 분석 차트 {chart_index}')
              st.markdown('###### 🔎 모수 금액 필터')
              filter_columns = st.columns(3)
              filtered_analysis_df = analysis_df
              for index, (column, label) in enumerate(filter_options.items()):
                options = sorted(analysis_df[column].unique().tolist())
                key = (
                    f'daily_eval_chart_{chart_index}_filter_{column}'
                )
                st.session_state[key] = [
                    value
                    for value in st.session_state.get(key, [])
                    if value in options
                ]
                with filter_columns[index % len(filter_columns)]:
                  selected_values = st.multiselect(
                      f'{label} 필터 (미선택 시 전체)',
                      options=options,
                      key=key,
                  )
                if selected_values:
                  filtered_analysis_df = filtered_analysis_df[
                      filtered_analysis_df[column].isin(selected_values)
                  ]
              if filtered_analysis_df.empty:
                st.info(
                    '선택한 모수 금액 필터 조건에 해당하는 평가 데이터가 없습니다.'
                )
                continue

              control_columns = st.columns([1.5, 2.5])
              dimension_key = (
                  f'daily_eval_chart_{chart_index}_dimension'
              )
              with control_columns[0]:
                selected_dimension = st.selectbox(
                    '분류 기준',
                    options=list(analysis_dimensions),
                    key=dimension_key,
                )
              dimension_column = analysis_dimensions[selected_dimension]
              dimension_options = sorted(
                  filtered_analysis_df[dimension_column]
                  .dropna()
                  .unique()
                  .tolist()
              )
              selected_items_key = (
                  f'daily_eval_chart_{chart_index}_items'
              )
              selection_signature_key = (
                  f'_daily_eval_chart_{chart_index}_signature'
              )
              selection_signature = (
                  dimension_column,
                  tuple(dimension_options),
              )
              if st.session_state.get(
                  selection_signature_key
              ) != selection_signature:
                st.session_state[selected_items_key] = dimension_options
                st.session_state[selection_signature_key] = (
                    selection_signature
                )
              else:
                st.session_state[selected_items_key] = [
                    value
                    for value in st.session_state.get(
                        selected_items_key, dimension_options
                    )
                    if value in dimension_options
                ]
              with control_columns[1]:
                selected_items = st.multiselect(
                    'DISPLAY 항목',
                    options=dimension_options,
                    key=selected_items_key,
                )
              chart_type = st.radio(
                  '차트 유형',
                  options=[
                      '누적 세로 막대',
                      '그룹형 세로 막대',
                      '꺾은선 그래프',
                  ],
                  horizontal=True,
                  key=f'daily_eval_chart_{chart_index}_type',
              )
              legend_position = st.selectbox(
                  '범례 위치',
                  options=['하단 배치', '우측 배치', '숨김'],
                  key=f'daily_eval_chart_{chart_index}_legend',
              )
              if not selected_items:
                st.info('표시할 항목을 하나 이상 선택해 주세요.')
                continue
              chart_default_colors = {
                  str(group): (
                      shared_color_map[str(group)]
                      if unify_chart_colors
                      else qualitative.Plotly[
                          index % len(qualitative.Plotly)
                      ]
                  )
                  for index, group in enumerate(selected_items)
              }
              color_item_key = (
                  f'daily_eval_chart_{chart_index}_color_item'
              )
              if st.session_state.get(color_item_key) not in selected_items:
                st.session_state[color_item_key] = selected_items[0]
              color_control_columns = st.columns(2)
              with color_control_columns[0]:
                selected_color_item = st.selectbox(
                    '색상을 지정할 범례 항목',
                    options=selected_items,
                    key=color_item_key,
                )
              with color_control_columns[1]:
                selected_color_item = str(selected_color_item)
                color_picker_key = (
                    f'daily_eval_chart_{chart_index}_color_'
                    f'{selected_color_item}'
                )
                manual_item_colors = st.session_state.get(
                    'daily_eval_shared_item_colors', {}
                )
                st.session_state[color_picker_key] = (
                    manual_item_colors.get(
                        selected_color_item,
                        chart_default_colors[selected_color_item],
                    )
                )
                st.color_picker(
                    '항목 색상',
                    key=color_picker_key,
                    on_change=save_daily_eval_item_color,
                    args=(selected_color_item, color_picker_key),
                )
              chart_data = (
                  filtered_analysis_df[
                      filtered_analysis_df[dimension_column].isin(
                          selected_items
                      )
                  ]
                  .groupby(
                      ['Date', dimension_column], dropna=False
                  )['총평가금액']
                  .sum()
                  .reset_index()
                  .dropna(subset=['Date'])
              )
              chart_groups = chart_data[
                  dimension_column
              ].dropna().unique().tolist()
              latest_filtered_df = filtered_analysis_df[
                  filtered_analysis_df['Date']
                  == filtered_analysis_df['Date'].max()
              ]
              ordered_chart_groups, current_chart_groups = (
                  order_groups_by_current_value(
                      latest_filtered_df,
                      dimension_column,
                      chart_groups,
                  )
              )
              selected_item_set = set(selected_items)
              chart_items_in_legend_order = [
                  group
                  for group in ordered_chart_groups
                  if group in selected_item_set
              ]
              if chart_type == '누적 세로 막대':
                chart_max_value = chart_data.groupby('Date')[
                    '총평가금액'
                ].sum().max()
              else:
                chart_max_value = chart_data['총평가금액'].max()
              if not pd.isna(chart_max_value):
                chart_max_values.append(float(chart_max_value))

              date_order = sorted(chart_data['Date'].unique().tolist())
              figure = go.Figure()
              for group in chart_items_in_legend_order:
                group_data = chart_data[
                    chart_data[dimension_column] == group
                ]
                manual_item_colors = st.session_state.get(
                    'daily_eval_shared_item_colors', {}
                )
                trace_color = manual_item_colors.get(
                    str(group), chart_default_colors[str(group)]
                )
                if chart_type in ('누적 세로 막대', '그룹형 세로 막대'):
                  figure.add_trace(go.Bar(
                      x=group_data['Date'],
                      y=group_data['총평가금액'],
                      name=format_holding_group_label(
                          group, dimension_column, current_chart_groups
                      ),
                      marker_color=trace_color,
                      hovertemplate=(
                          '₩%{y:,.0f}<extra>%{fullData.name}</extra>'
                      ),
                  ))
                else:
                  figure.add_trace(go.Scatter(
                      x=group_data['Date'],
                      y=group_data['총평가금액'],
                      name=format_holding_group_label(
                          group, dimension_column, current_chart_groups
                      ),
                      mode='lines+markers',
                      marker_color=trace_color,
                      line_color=trace_color,
                      hovertemplate=(
                          '₩%{y:,.0f}<extra>%{fullData.name}</extra>'
                      ),
                  ))
              legend_config, show_legend, chart_margin = (
                  build_legend_config(legend_position)
              )
              figure.update_layout(
                  title=f'일자별 총 평가 금액 ({selected_dimension})',
                  barmode=(
                      'stack'
                      if chart_type == '누적 세로 막대'
                      else 'group'
                      if chart_type == '그룹형 세로 막대'
                      else None
                  ),
                  hovermode='closest',
                  height=600,
                  yaxis_title='총 평가금액 (KRW)',
                  legend=legend_config,
                  showlegend=show_legend,
                  margin=chart_margin,
              )
              figure.update_xaxes(
                  type='category',
                  categoryorder='array',
                  categoryarray=date_order,
              )
              figure.update_yaxes(tickprefix='₩', tickformat=',.0f')
              selection_signature = (
                  dimension_column,
                  tuple(selected_items),
                  tuple(
                      (
                          column,
                          tuple(
                              st.session_state.get(
                                  f'daily_eval_chart_{chart_index}_filter_{column}',
                                  [],
                              )
                          ),
                      )
                      for column in filter_options
                  ),
              )
              selection_token = abs(hash(selection_signature))
              chart_figures.append((
                  chart_container,
                  chart_index,
                  figure,
                  filtered_analysis_df,
                  dimension_column,
                  selected_items,
                  chart_items_in_legend_order,
                  selection_token,
              ))
          if unify_chart_y_axis and chart_figures:
            shared_y_max = (
                manual_y_max
                if manual_y_max > 0
                else max(max(chart_max_values, default=0.0), 1.0)
            )
            for _, _, figure, *_ in chart_figures:
              figure.update_yaxes(range=[0, shared_y_max])
          for (
              chart_container,
              chart_index,
              figure,
              filtered_analysis_df,
              dimension_column,
              selected_items,
              chart_items_in_legend_order,
              selection_token,
          ) in chart_figures:
            with chart_container:
              can_drill_down = dimension_column in analysis_dimensions.values()
              chart_event = render_resizable_plotly_chart(
                  figure,
                  key=(
                      f'daily_eval_chart_{chart_index}_'
                      f'{selection_token}'
                  ),
                  on_select='rerun' if can_drill_down else None,
                  selection_mode='points' if can_drill_down else None,
                  display_frequency_key=(
                      f'daily_eval_chart_{chart_index}_display_frequency'
                  ),
              )
              if not can_drill_down:
                continue
              selected_parent = None
              chart_selection = (
                  getattr(chart_event, 'selection', None)
                  if chart_event is not None else None
              )
              selection_points = getattr(
                  chart_selection, 'points', []
              )
              for point in selection_points:
                try:
                  curve_number = int(point.get('curve_number'))
                except (TypeError, ValueError):
                  continue
                if 0 <= curve_number < len(chart_items_in_legend_order):
                  selected_parent = chart_items_in_legend_order[curve_number]
                  break
              if selected_parent is None:
                st.caption(
                    '차트의 데이터 점을 클릭하면 재분류 기준을 선택할 수 있습니다.'
                )
                continue

              parent_items_key = (
                  f'daily_eval_chart_{chart_index}_drilldown_parents_'
                  f'{selection_token}'
              )
              if parent_items_key not in st.session_state:
                st.session_state[parent_items_key] = [selected_parent]
              else:
                st.session_state[parent_items_key] = [
                    value
                    for value in st.session_state[parent_items_key]
                    if value in selected_items
                ]
              selected_parents = st.multiselect(
                  '하위 분류를 볼 상위 항목 (복수 선택 가능)',
                  options=selected_items,
                  key=parent_items_key,
              )
              if not selected_parents:
                st.info('상위 항목을 하나 이상 선택해 주세요.')
                continue

              drilldown_key = (
                  f'daily_eval_chart_{chart_index}_drilldown_dimension_'
                  f'{selection_token}'
              )
              selected_drilldown_dimension = st.session_state.get(
                  drilldown_key,
                  default_drilldown_dimensions.get(
                      dimension_column, 'CATEGORY1별'
                  ),
              )
              if isinstance(selected_drilldown_dimension, (list, tuple)):
                selected_drilldown_dimension = (
                  selected_drilldown_dimension[0]
                  if selected_drilldown_dimension
                  else None
                )
              if selected_drilldown_dimension not in drilldown_options:
                selected_drilldown_dimension = (
                  default_drilldown_dimensions.get(
                      dimension_column, 'CATEGORY1별'
                  )
                )
              st.session_state[drilldown_key] = selected_drilldown_dimension
              child_label = st.selectbox(
                  '선택 항목 재분류 기준 (1개)',
                  options=list(drilldown_options),
                  key=drilldown_key,
              )
              child_column = drilldown_options[child_label]
              child_source = filtered_analysis_df[
                  filtered_analysis_df[dimension_column].isin(
                      selected_parents
                  )
              ]
              child_data = (
                  child_source.groupby(
                      ['Date', child_column], dropna=False
                  )['총평가금액']
                  .sum()
                  .reset_index()
                  .dropna(subset=['Date'])
              )
              child_group_column = '_drilldown_group'
              child_data[child_group_column] = child_data[
                  child_column
              ].astype(str)
              child_options = sorted(
                  child_data[child_group_column]
                  .dropna()
                  .unique()
                  .tolist()
              )
              if child_data.empty:
                continue
              latest_child_source = child_source[
                  child_source['Date'] == child_source['Date'].max()
              ]
              child_options, current_child_groups = (
                  order_groups_by_current_value(
                      latest_child_source,
                      child_column,
                      child_options,
                  )
              )

              parent_heading = (
                  str(selected_parents[0])
                  if len(selected_parents) == 1
                  else f'상위 항목 {len(selected_parents)}개'
              )
              st.markdown(
                  f'###### {parent_heading} → {child_label} 하위 분석'
              )
              child_chart_type_options = [
                  '누적 세로 막대',
                  '그룹형 세로 막대',
                  '꺾은선 그래프',
              ]
              child_chart_type_key = (
                  f'daily_eval_chart_{chart_index}_drilldown_type_'
                  f'{selection_token}'
              )
              if st.session_state.get(
                  child_chart_type_key
              ) not in child_chart_type_options:
                st.session_state[child_chart_type_key] = chart_type
              child_legend_key = (
                  f'daily_eval_chart_{chart_index}_drilldown_legend_'
                  f'{selection_token}'
              )
              child_legend_options = ['하단 배치', '우측 배치', '숨김']
              if st.session_state.get(
                  child_legend_key
              ) not in child_legend_options:
                st.session_state[child_legend_key] = legend_position

              child_control_columns = st.columns([2, 1])
              with child_control_columns[0]:
                child_chart_type = st.radio(
                    '하위 차트 유형',
                    options=child_chart_type_options,
                    horizontal=True,
                    key=child_chart_type_key,
                )
              with child_control_columns[1]:
                child_legend_position = st.selectbox(
                    '하위 차트 범례 위치',
                    options=child_legend_options,
                    key=child_legend_key,
                )

              child_figure = go.Figure()
              for child_item in child_options:
                child_group = child_data[
                    child_data[child_group_column] == child_item
                ]
                child_color = (
                    shared_color_map.get(str(child_item))
                    if unify_chart_colors
                    else None
                )
                if child_chart_type in (
                    '누적 세로 막대',
                    '그룹형 세로 막대',
                ):
                  child_figure.add_trace(go.Bar(
                      x=child_group['Date'],
                      y=child_group['총평가금액'],
                      name=format_holding_group_label(
                          child_item,
                          child_column,
                          current_child_groups,
                      ),
                      marker_color=child_color,
                      hovertemplate=(
                          '₩%{y:,.0f}<extra>%{fullData.name}</extra>'
                      ),
                  ))
                else:
                  child_figure.add_trace(go.Scatter(
                      x=child_group['Date'],
                      y=child_group['총평가금액'],
                      name=format_holding_group_label(
                          child_item,
                          child_column,
                          current_child_groups,
                      ),
                      mode='lines+markers',
                      marker_color=child_color,
                      line_color=child_color,
                      hovertemplate=(
                          '₩%{y:,.0f}<extra>%{fullData.name}</extra>'
                      ),
                  ))
              child_legend_config, child_show_legend, child_margin = (
                  build_legend_config(child_legend_position)
              )
              child_figure.update_layout(
                  title=f'일자별 총 평가 금액 ({child_label})',
                  barmode=(
                      'stack'
                      if child_chart_type == '누적 세로 막대'
                      else 'group'
                      if child_chart_type == '그룹형 세로 막대'
                      else None
                  ),
                  hovermode='closest',
                  height=500,
                  yaxis_title='총평가금액 (KRW)',
                  legend=child_legend_config,
                  showlegend=child_show_legend,
                  margin=child_margin,
              )
              child_date_order = sorted(
                  child_data['Date'].unique().tolist()
              )
              child_figure.update_xaxes(
                  type='category',
                  categoryorder='array',
                  categoryarray=child_date_order,
              )
              child_figure.update_yaxes(
                  tickprefix='₩', tickformat=',.0f'
              )
              render_resizable_plotly_chart(
                  child_figure,
                  key=(
                      f'daily_eval_chart_{chart_index}_drilldown_'
                      f'{selection_token}'
                  ),
                  display_frequency_key=(
                      f'daily_eval_chart_{chart_index}_'
                      'drilldown_display_frequency'
                  ),
              )
      elif active_views:
        tabs_key = 'trend_report_views'
        default_tab = st.session_state.get(tabs_key, active_views[0])
        if default_tab not in active_views:
          default_tab = active_views[0]
        st.session_state[tabs_key] = default_tab
        tabs = st.tabs(active_views, key=tabs_key, default=default_tab)
        for tab, v_type in zip(tabs, active_views):
          with tab:
            if v_type == '전체 합산':
              render_total_whose_charts(calc_df)
            elif v_type == '계좌별':
              draw_group_summary_charts(calc_df, 'account_num', '계좌별')
            elif v_type == '증권사(Broker)별':
              draw_group_summary_charts(calc_df, 'broker', '증권사별')
            elif v_type == '계좌유형별':
              draw_group_summary_charts(calc_df, 'account_type', '계좌유형별')
            elif v_type == 'Category 1별':
              draw_group_summary_charts(calc_df, 'category1', 'Category 1별')
            elif v_type == 'Category 2별':
              draw_group_summary_charts(calc_df, 'category2', 'Category 2별')
            elif v_type == 'Category 4별':
              draw_group_summary_charts(calc_df, 'category4', 'Category 4별')
            elif v_type == '보유항목별':
              draw_group_summary_charts(calc_df, 'item_name', '보유항목별')
      else:
        st.info('표시할 트렌드 관점을 선택해 주세요.')
    elif menu == '일자별 총 평가 금액 항목별 분석':
      st.info(
          '트렌드 리포트와 동일하게 조회 조건을 선택하고 '
          '데이터 계산 실행을 눌러주세요.'
      )

# -----------------------------------------------------------------------------
# 메뉴 2: 계좌 별칭 관리
# -----------------------------------------------------------------------------
elif menu == '계좌 별칭 관리':
  st.header('🏷 계좌 별칭 관리')
  conn = get_connection()
  pf_df = pd.read_sql('SELECT DISTINCT broker, account_num, account_type FROM portfolio', conn)
  conn.close()

  if pf_df.empty:
    st.warning('등록된 포트폴리오 데이터가 없습니다.')
  else:
    conn = get_connection()
    current_aliases = pd.read_sql('SELECT * FROM account_alias', conn)
    conn.close()
    alias_dict = dict(zip(current_aliases['account_num'], current_aliases['alias']))

    st.markdown('##### 각 계좌 번호별로 직관적인 별칭을 부여할 수 있습니다.')
    with st.container():
      updated_aliases = {}
      for _, row in pf_df.iterrows():
        b_name = row['broker']
        acc_num = str(row['account_num'])
        acc_type = row['account_type']
        current_val = alias_dict.get(acc_num, '')
        new_val = st.text_input(
            f'[{b_name}] 계좌번호: {acc_num} (유형: {acc_type})',
            value=current_val,
            key=f'alias_{acc_num}',
        )
        updated_aliases[acc_num] = new_val

      submitted = st.button('💾 별칭 저장')
      if submitted:
        conn = get_connection()
        c = conn.cursor()
        for acc_num, alias in updated_aliases.items():
          c.execute(
              'INSERT OR REPLACE INTO account_alias (account_num, alias) VALUES'
              ' (?, ?)',
              (acc_num, alias),
          )
        conn.commit()
        conn.close()
        st.success('계좌 별칭이 성공적으로 저장되었습니다!')
        st.rerun()

# -----------------------------------------------------------------------------
# 메뉴: 종목 분류 관리 (신규 기능)
# -----------------------------------------------------------------------------
elif menu == '종목 분류 관리':
  st.header('🏷️ 종목 분류(Category) 일괄 관리 및 수정')
  st.info(
      '💡 현재 DB에 등록된 모든 보유 종목의 분류(Category 1~4)를 한눈에 확인하고 웹에서 직접 수정할 수 있습니다.\n\n'
      '여기서 수정한 분류 정보는 **과거 모든 일자의 포트폴리오 데이터와 백업 DB에 일괄 자동 적용**됩니다.'
  )

  item_cat_df = get_all_item_categories()

  if item_cat_df.empty:
    st.warning('등록된 포트폴리오 및 종목 데이터가 없습니다. 먼저 포트폴리오를 업로드해 주세요.')
  else:
    f_c1, f_c2 = st.columns([2, 1])
    with f_c1:
      search_kw = st.text_input('🔍 종목명 또는 티커 검색', placeholder='예: LITE, IGM, BE, DRAM 등')
    with f_c2:
      st.write(f'총 등록 종목 수: **{len(item_cat_df)}**개')

    display_df = item_cat_df.copy()
    if search_kw.strip():
      kw = search_kw.strip().lower()
      display_df = display_df[
          display_df['item_name'].astype(str).str.lower().str.contains(kw) |
          display_df['ticker'].astype(str).str.lower().str.contains(kw)
      ]

    st.markdown('##### 📝 종목별 분류 정보 테이블 (수정 후 아래 저장 버튼 클릭)')

    edited_cat_df = st.data_editor(
        display_df,
        disabled=['ticker', 'item_name'],
        use_container_width=True,
        key='item_category_editor',
        column_config={
            'ticker': st.column_config.TextColumn('티커 (Ticker)', help='종목 티커 (식별자, 수정 불가)'),
            'item_name': st.column_config.TextColumn('종목명 (Item Name)', help='종목명 (식별자, 수정 불가)'),
            'category1': st.column_config.TextColumn('Category 1 (대분류)', help='예: 주식, ETF, 현금 등'),
            'category2': st.column_config.TextColumn('Category 2 (중분류)', help='예: 미국주식, 국내ETF 등'),
            'category3': st.column_config.TextColumn('Category 3 (소분류)', help='예: IT, 반도체 등'),
            'category4': st.column_config.TextColumn('Category 4 (세부분류)', help='예: 광통신, AI소프트웨어 등'),
        }
    )

    btn_c1, btn_c2 = st.columns([3, 2])
    with btn_c1:
      if st.button('💾 변경된 종목 분류 전체 DB에 일괄 저장 및 적용', type='primary'):
        with st.spinner('변경된 분류 정보를 전체 포트폴리오 DB에 반영 중입니다...'):
          save_item_categories(edited_cat_df)
          sync_latest_categories_to_portfolio()
        st.success('✅ 모든 종목의 분류 정보가 성공적으로 전체 포트폴리오(과거 전 일자)에 반영되었습니다!')
        st.rerun()

    with btn_c2:
      if st.button('🔄 최신 포트폴리오 기준으로 전체 재동기화'):
        with st.spinner('최신 포트폴리오 기준으로 동기화 중...'):
          sync_latest_categories_to_portfolio()
        st.success('최신 포트폴리오 기준 카테고리 동기화가 완료되었습니다!')
        st.rerun()

# -----------------------------------------------------------------------------
# 메뉴 3: 포트폴리오 업로드
# -----------------------------------------------------------------------------
elif menu == '포트폴리오 업로드':
  st.header('📤 포트폴리오 엑셀 업로드')
  uploaded_file = st.file_uploader(
      '포트폴리오 엑셀 파일(.xlsx)을 업로드하세요', type=['xlsx']
  )

  if uploaded_file is not None:
    try:
      df_upload = pd.read_excel(uploaded_file)
      st.write('미리보기 (상위 5행):', df_upload.head())

      if st.button('📥 데이터베이스에 적재하기'):
        col_map = {
            '기준일자': 'record_date',
            '증권사': 'broker',
            '계좌번호': 'account_num',
            '계좌명': 'account_name',
            '계좌유형': 'account_type',
            '종목명': 'item_name',
            '티커': 'ticker',
            'category1': 'category1',
            'category2': 'category2',
            'category3': 'category3',
            'category4': 'category4',
            '수량': 'quantity',
            '매수단가': 'purchase_price',
            'buy_price': 'purchase_price',
            '현재가': 'current_price',
            '평가금액': 'eval_price',
            '평가손익': 'eval_profit_loss',
            '수익률': 'return_rate',
            '비중': 'portfolio_weight',
            '통화': 'currency',
            'whose': 'whose',
            '소유자': 'whose',
            '소유주': 'whose'
        }

        rename_dict = {k: v for k, v in col_map.items() if k in df_upload.columns}
        df_db = df_upload.rename(columns=rename_dict)

        if 'record_date' in df_db.columns:
          df_db['record_date'] = pd.to_datetime(df_db['record_date']).dt.strftime('%Y-%m-%d')

        conn = get_connection()
        c = conn.cursor()

        target_cols = [
            'record_date', 'broker', 'account_num', 'account_name', 'account_type',
            'item_name', 'ticker', 'category1', 'category2', 'category3', 'category4',
            'quantity', 'purchase_price', 'current_price', 'eval_price',
            'eval_profit_loss', 'return_rate', 'portfolio_weight', 'currency', 'whose'
        ]

        for col in target_cols:
          if col not in df_db.columns:
            df_db[col] = None

        df_db = df_db[target_cols]

        # Replace only snapshots for accounts present in this upload.
        # Deleting by date alone removes other owners' accounts when an
        # owner-specific workbook (for example, SH only) is uploaded.
        account_keys = df_db[
            ['record_date', 'broker', 'account_num', 'whose']
        ].drop_duplicates()
        for _, account_key in account_keys.iterrows():
          account_num = account_key['account_num']
          if pd.isna(account_num) or not str(account_num).strip():
            continue
          key_values = tuple(
              None if pd.isna(account_key[column]) else account_key[column]
              for column in ('record_date', 'broker', 'account_num', 'whose')
          )
          c.execute(
              '''DELETE FROM portfolio
                 WHERE record_date IS ?
                   AND broker IS ?
                   AND account_num IS ?
                   AND whose IS ?''',
              key_values,
          )

        df_db.to_sql('portfolio', conn, if_exists='append', index=False)
        conn.commit()
        conn.close()

        # 업로드된 최신 포트폴리오의 분류 항목을 기존 DB 전체에도 일괄 동기화
        sync_latest_categories_to_portfolio()

        st.success('데이터베이스 적재가 완료되었습니다! (최신 입력된 종목 분류 항목이 기존 DB 전체에도 일괄 적용되었습니다)')
    except Exception as e:
      st.error(f'파일 처리 중 오류가 발생했습니다: {e}')

# -----------------------------------------------------------------------------
# 메뉴 4: 원금 및 입출금 관리
# -----------------------------------------------------------------------------
elif menu == '원금 및 입출금 관리':
  st.header('💰 최초 원금 및 현금흐름(입출금) 관리')

  tab1, tab2, tab3 = st.tabs([
      '🏦 계좌별 최초 원금 설정',
      '💸 계좌별 입출금 입력',
      '📅 BJ 2025년 말 평가액 기준',
  ])

  with tab1:
    st.subheader('계좌별 최초 시작 원금 등록 및 수정')
    conn = get_connection()
    pf_accs = pd.read_sql(
        'SELECT DISTINCT broker, account_num FROM portfolio', conn
    )
    init_p_df = pd.read_sql('SELECT * FROM initial_principal', conn)
    conn.close()

    init_p_dict = dict(
        zip(init_p_df['account_num'].astype(str), init_p_df['initial_amount'])
    )

    if pf_accs.empty:
      st.info('포트폴리오에 등록된 계좌가 없습니다.')
    else:
      with st.container():
        new_init_vals = {}
        for _, row in pf_accs.iterrows():
          b_name = row['broker']
          acc_num = str(row['account_num'])
          alias = alias_map.get(acc_num, '')
          disp_name = f'[{b_name}] {acc_num} ({alias})' if alias else f'[{b_name}] {acc_num}'
          curr_val = float(init_p_dict.get(acc_num, 0.0))

          val = st.number_input(
              f'{disp_name} 최초 원금 (KRW ₩)',
              value=curr_val,
              step=100000.0,
              format='%.0f',
              key=f'init_p_{acc_num}',
          )
          new_init_vals[acc_num] = (b_name, val)

        sub_p = st.button('💾 최초 원금 저장')
        if sub_p:
          conn = get_connection()
          c = conn.cursor()
          for acc_num, (b_name, val) in new_init_vals.items():
            c.execute(
                'INSERT OR REPLACE INTO initial_principal (account_num, broker, initial_amount) VALUES (?, ?, ?)',
                (acc_num, b_name, val),
            )
          conn.commit()
          conn.close()
          st.success('최초 원금이 저장되었습니다!')
          st.rerun()

  with tab2:
    st.subheader('💸 계좌별 입출금 내역 등록 및 관리')
    st.caption(
        '계좌, 거래일, 구분(입금/출금), 금액(원), 비고를 등록하고 관리합니다. '
        '거래일이 조회 구간의 시작일과 종료일 사이에 포함되면 평가손익과 올해 누적손익에 반영됩니다. '
        '하단의 다중 필터링(WHOSE, 계좌유형, 계좌, 연도, 월)을 통해 원하는 내역만 모아볼 수 있으며, '
        '필터를 선택하지 않으면 모든 내역이 기본 표시됩니다. '
        '웹 테이블(Data Editor) 내에서 거래일, 계좌번호, 구분, 금액, 비고를 직접 수정/추가/삭제할 수 있습니다.'
    )
    conn = get_connection()
    pf_accs = pd.read_sql(
        'SELECT DISTINCT broker, account_num, account_type, account_name, whose FROM portfolio', conn
    )
    cf_df = pd.read_sql(
        'SELECT * FROM cash_flow ORDER BY trans_date DESC, id DESC', conn
    )
    init_p_df = pd.read_sql('SELECT * FROM initial_principal', conn)
    conn.close()

    # 계좌 메타데이터 생성 및 연금/일반 유형 분류
    def get_acc_type_group(atype):
      atype_str = str(atype).strip() if pd.notna(atype) else ''
      if any(k in atype_str for k in ['연금', 'IRP', '퇴직', 'DC', 'DB', '개인연금']):
        return '연금'
      return '일반'

    acc_meta_map = {}
    account_options = []
    account_by_label = {}
    registered_acc_nums = []

    for _, account_row in pf_accs.iterrows():
      acc_num = str(account_row['account_num'])
      norm_acc = normalize_account_num(acc_num)
      broker = str(account_row['broker']) if pd.notna(account_row['broker']) else '증권사 미지정'
      raw_acc_type = str(account_row['account_type']) if pd.notna(account_row['account_type']) else '일반'
      type_group = get_acc_type_group(raw_acc_type)
      whose_val = resolve_account_whose(acc_num, account_row.get('whose'), broker, alias_map)
      alias = alias_map.get(acc_num, '')
      cash_label_text = f'{alias} {account_row.get("account_name", "")}'.upper()
      type_pivot = (
          'CASH'
          if any(token in cash_label_text for token in ['CASH', 'CMA', '현금'])
          else type_group
      )
      label = (
          f'[{broker}] {acc_num} ({alias}) [{type_group}|{whose_val}]'
          if alias else f'[{broker}] {acc_num} [{type_group}|{whose_val}]'
      )
      if norm_acc not in acc_meta_map:
        acc_meta_map[norm_acc] = {
            'account_num': acc_num,
            'broker': broker,
            'account_type': raw_acc_type,
            'account_type_group': type_group,
            'account_type_pivot': type_pivot,
            'whose': whose_val,
            'alias': alias,
            'label': label,
        }
        account_options.append(label)
        account_by_label[label] = acc_num
      if acc_num not in registered_acc_nums:
        registered_acc_nums.append(acc_num)

    # 신규 등록 폼
    with st.expander('➕ 신규 입출금 내역 간편 등록', expanded=False):
      with st.container():
        col_cf1, col_cf2, col_cf3 = st.columns([2, 1, 1])
        with col_cf1:
          selected_account_label = st.selectbox(
              '계좌 선택',
              options=account_options if account_options else ['등록된 계좌 없음'],
              key='cash_flow_account_selector',
          )
          cf_note = st.text_input(
              '비고 (예: 추가 시드 입금, 생활비 출금 등)',
              key='cash_flow_note',
          )
        with col_cf2:
          cf_date = st.date_input(
              '거래 일자', value=date.today(), key='cash_flow_date'
          )
          flow_type = st.radio(
              '구분',
              options=['입금', '출금'],
              horizontal=True,
              key='cash_flow_type',
          )
        with col_cf3:
          cf_amount = st.number_input(
              '금액 (KRW ₩)', min_value=0.0, value=0.0,
              step=100000.0, format='%.0f', key='cash_flow_amount',
          )
          save_cash_flow = st.button('➕ 입출금 내역 저장')

        if save_cash_flow:
          if not account_options or selected_account_label not in account_by_label:
            st.warning('유효한 계좌를 선택해 주세요.')
          elif cf_amount <= 0:
            st.warning('입출금 금액은 0보다 커야 합니다.')
          else:
            target_acc_num = account_by_label[selected_account_label]
            conn = get_connection()
            cursor = conn.cursor()
            cursor.execute(
                'INSERT INTO cash_flow '
                '(trans_date, account_num, flow_type, amount, note) '
                'VALUES (?, ?, ?, ?, ?)',
                (
                    cf_date.strftime('%Y-%m-%d'),
                    target_acc_num,
                    flow_type,
                    cf_amount,
                    cf_note.strip(),
                ),
            )
            conn.commit()
            conn.close()
            st.success('입출금 내역이 성공적으로 저장되었습니다.')
            st.rerun()

    st.write('---')
    st.subheader('📊 WHOSE·계좌별 입출금 및 원금 요약')
    st.caption(
        '선택한 연도와 월의 입금·출금·순입출금 합계와 월별 누적 순입출금을 확인할 수 있습니다. '
        '전체 원금은 최초 원금에 전체 기간의 순입출금을 더한 값으로 표시합니다.'
    )

    summary_cf = cf_df.copy()
    if summary_cf.empty:
      summary_cf = pd.DataFrame(
          columns=['account_num', 'trans_date', 'flow_type', 'amount']
      )
    summary_cf['_acc_norm'] = summary_cf['account_num'].map(normalize_account_num)
    summary_cf['whose'] = summary_cf['_acc_norm'].map(
        lambda key: acc_meta_map.get(key, {}).get('whose', '미지정')
    )
    summary_cf['broker'] = summary_cf['_acc_norm'].map(
        lambda key: acc_meta_map.get(key, {}).get('broker', '증권사 미지정')
    )
    summary_cf['account_type'] = summary_cf['_acc_norm'].map(
        lambda key: acc_meta_map.get(key, {}).get('account_type', '일반')
    )
    summary_cf['account_type_group'] = summary_cf['_acc_norm'].map(
        lambda key: acc_meta_map.get(key, {}).get('account_type_group', '일반')
    )
    summary_cf['account_type_pivot'] = summary_cf['_acc_norm'].map(
        lambda key: acc_meta_map.get(key, {}).get('account_type_pivot', '일반')
    )
    summary_cf['account_label'] = summary_cf['_acc_norm'].map(
        lambda key: acc_meta_map.get(key, {}).get('label', str(key))
    )
    summary_cf['dt'] = pd.to_datetime(summary_cf['trans_date'], errors='coerce')
    summary_cf['year'] = summary_cf['dt'].dt.year
    summary_cf['month'] = summary_cf['dt'].dt.month
    summary_cf['amount_clean'] = summary_cf['amount'].map(parse_cash_flow_amount)
    summary_cf['_flow_type'] = summary_cf['flow_type'].map(normalize_cash_flow_type)
    summary_cf['입금액'] = np.where(
        summary_cf['_flow_type'] == '입금', summary_cf['amount_clean'], 0.0
    )
    summary_cf['출금액'] = np.where(
        summary_cf['_flow_type'] == '출금', summary_cf['amount_clean'], 0.0
    )
    summary_cf['순입출금액'] = summary_cf['입금액'] - summary_cf['출금액']

    available_years = sorted(
        [int(year) for year in summary_cf['year'].dropna().unique()], reverse=True
    )
    filter_col1, filter_col2 = st.columns([2, 3])
    with filter_col1:
      selected_summary_years = st.multiselect(
          '조회 연도 (ALL 선택 시 전체 연도)',
          options=['ALL'] + available_years,
          default=['ALL'],
          key='cash_flow_summary_years',
      )
    with filter_col2:
      selected_summary_months = st.multiselect(
          '조회 월 (미선택 시 전체 월)',
          options=list(range(1, 13)),
          default=[],
          format_func=lambda month: f'{month}월',
          key='cash_flow_summary_months',
      )

    selected_year_values = (
        available_years
        if not selected_summary_years or 'ALL' in selected_summary_years
        else selected_summary_years
    )
    selected_month_values = selected_summary_months or list(range(1, 13))
    period_cf = summary_cf[
        summary_cf['year'].isin(selected_year_values)
        & summary_cf['month'].isin(selected_month_values)
        & summary_cf['amount_clean'].notna()
    ].copy()

    group_dim_labels = {
        'year': '연도',
        'month': '월',
        'whose': 'WHOSE',
        'account_type_pivot': '계좌유형(CASH/연금/일반)',
        'account_label': '계좌',
    }
    group_dim_options = list(group_dim_labels)
    selected_row_dims = st.multiselect(
        '행 구분 기준 (여러 개 선택 가능)',
        options=group_dim_options,
        default=['year', 'month', 'whose', 'account_label'],
        format_func=lambda key: group_dim_labels[key],
        key='cash_flow_summary_row_dims',
        help='행 기준을 여러 개 선택하면 계층별 부분합이 표시됩니다.',
    )
    column_dim_options = [
        key for key in group_dim_options if key not in selected_row_dims
    ]
    column_state_key = 'cash_flow_summary_column_dim'
    valid_column_options = ['없음'] + column_dim_options
    default_column_dim = (
        'account_type_pivot'
        if 'account_type_pivot' in column_dim_options else '없음'
    )
    if st.session_state.get(column_state_key) not in valid_column_options:
      st.session_state[column_state_key] = default_column_dim
    selected_column_dim = st.selectbox(
        '열 구분 기준 (피벗 열)',
        options=['없음'] + column_dim_options,
        format_func=lambda key: '없음' if key == '없음' else group_dim_labels[key],
        key=column_state_key,
        help='예: 계좌유형(CASH/연금/일반)을 선택하면 열에 유형별 금액과 총합계를 표시합니다.',
    )
    selected_column_dim = (
        None if selected_column_dim == '없음' else selected_column_dim
    )
    if selected_row_dims:
      first_group_state_key = 'cash_flow_summary_first_group_dim'
      if st.session_state.get(first_group_state_key) not in selected_row_dims:
        st.session_state[first_group_state_key] = selected_row_dims[0]
      first_group_dim = st.selectbox(
          '가장 먼저 표시할 행 기준',
          options=selected_row_dims,
          format_func=lambda key: group_dim_labels[key],
          key=first_group_state_key,
      )
      ordered_group_dims = [first_group_dim] + [
          key for key in selected_row_dims if key != first_group_dim
      ]
    else:
      ordered_group_dims = []

    display_dim_labels = {
        'year': '연도',
        'month': '월',
        'whose': 'WHOSE',
        'account_type_pivot': '계좌유형(CASH/연금/일반)',
        'account_label': '계좌',
    }

    def make_grouped_summary(
        source_df, row_dims, column_dim, metric_columns
    ):
      """Create pivot columns, hierarchical row subtotals, and grand totals."""
      display_columns = [display_dim_labels[key] for key in row_dims]
      output_rows = []
      column_values = []
      column_value_labels = {}
      if column_dim and column_dim in source_df.columns and not source_df.empty:
        column_values = sorted(
            source_df[column_dim].fillna('미분류').astype(str).unique().tolist()
        )
        for value in column_values:
          label = value
          if column_dim in ('year', 'month') and value != '미분류':
            try:
              label = str(int(float(value)))
              if column_dim == 'month':
                label = f'{label}월'
            except (TypeError, ValueError):
              pass
          column_value_labels[value] = label
      value_columns = (
          [f'{column_value_labels[column_value]} | {metric}'
           for column_value in column_values for metric in metric_columns]
          + [f'총합계 | {metric}' for metric in metric_columns]
          if column_dim else metric_columns
      )

      def append_summary_row(frame, prefix, row_label):
        row = {'집계구분': row_label}
        for index, key in enumerate(row_dims):
          label = display_dim_labels[key]
          row[label] = prefix[index] if index < len(prefix) else ''
        if column_dim:
          category_values = frame[column_dim].fillna('미분류').astype(str)
          for column_value in column_values:
            category_frame = frame[category_values == column_value]
            category_totals = category_frame[metric_columns].sum(numeric_only=True)
            for metric in metric_columns:
              row[f'{column_value_labels[column_value]} | {metric}'] = float(
                  category_totals.get(metric, 0.0)
              )
          totals = frame[metric_columns].sum(numeric_only=True)
          for metric in metric_columns:
            row[f'총합계 | {metric}'] = float(totals.get(metric, 0.0))
        else:
          totals = frame[metric_columns].sum(numeric_only=True)
          for metric in metric_columns:
            row[metric] = float(totals.get(metric, 0.0))
        output_rows.append(row)

      def add_group_rows(frame, depth, prefix):
        if depth >= len(row_dims):
          append_summary_row(frame, prefix, '상세')
          return
        key = row_dims[depth]
        for group_value, child in frame.groupby(key, dropna=False, sort=True):
          clean_value = '' if pd.isna(group_value) else group_value
          if key in ('year', 'month') and clean_value != '':
            try:
              clean_value = int(float(clean_value))
            except (TypeError, ValueError):
              pass
          child_prefix = prefix + [clean_value]
          add_group_rows(child, depth + 1, child_prefix)
          if depth < len(row_dims) - 1:
            append_summary_row(
                child, child_prefix,
                f'{display_dim_labels[key]} 소계',
            )

      if source_df.empty:
        empty_columns = ['집계구분'] + display_columns + value_columns
        empty_df = pd.DataFrame(columns=empty_columns)
        if column_dim:
          empty_df.columns = pd.MultiIndex.from_tuples(
              [('', '집계구분')]
              + [('행 레이블', label) for label in display_columns]
              + [
                  (column_value_labels[column_value], metric)
                  for column_value in column_values
                  for metric in metric_columns
              ]
              + [('총합계', metric) for metric in metric_columns]
          )
        return empty_df
      if row_dims:
        add_group_rows(source_df, 0, [])
      append_summary_row(source_df, [], '전체 합산')
      result_df = pd.DataFrame(output_rows, columns=(
          ['집계구분'] + display_columns + value_columns
      ))
      if column_dim:
        result_df.columns = pd.MultiIndex.from_tuples(
            [('', '집계구분')]
            + [('행 레이블', label) for label in display_columns]
            + [
                (column_value_labels[column_value], metric)
                for column_value in column_values
                for metric in metric_columns
            ]
            + [('총합계', metric) for metric in metric_columns]
        )
      return result_df

    def summary_metric_format(df, metric_names):
      format_map = {}
      for column in df.columns:
        metric_name = column[-1] if isinstance(column, tuple) else column
        if metric_name in metric_names:
          format_map[column] = '₩{:,.0f}'
      return format_map

    # Account-level principal = initial principal + lifetime net cash flow.
    principal_rows = pf_accs.copy()
    if not principal_rows.empty:
      principal_rows['account_num'] = principal_rows['account_num'].astype(str)
      principal_rows = principal_rows.drop_duplicates('account_num')
      principal_rows['account_num_norm'] = principal_rows['account_num'].map(
          normalize_account_num
      )
      principal_rows['whose'] = principal_rows.apply(
          lambda row: resolve_account_whose(
              row['account_num'], row.get('whose'), row.get('broker'), alias_map
          ),
          axis=1,
      )
      initial_by_account = dict(zip(
          init_p_df['account_num'].astype(str),
          pd.to_numeric(init_p_df['initial_amount'], errors='coerce').fillna(0),
      )) if not init_p_df.empty else {}
      lifetime_flow = summary_cf.groupby('_acc_norm')['순입출금액'].sum()
      principal_rows['최초 원금'] = principal_rows['account_num'].map(
          lambda account: float(initial_by_account.get(account, 0.0))
      )
      principal_rows['전체 기간 순입출금'] = principal_rows[
          'account_num_norm'
      ].map(lifetime_flow).fillna(0.0)
      principal_rows['전체 원금'] = (
          principal_rows['최초 원금'] + principal_rows['전체 기간 순입출금']
      )
      principal_rows['계좌'] = principal_rows.apply(
          lambda row: (
              f"{row['broker']} | {row['account_num']}"
              if pd.notna(row.get('broker')) else str(row['account_num'])
          ),
          axis=1,
      )

    # Selected-period summary grouped by the chosen dimensions.
    st.markdown('##### 선택 기간 입출금 누적')
    summary_group_dims = ordered_group_dims + (
        [selected_column_dim] if selected_column_dim else []
    )
    period_summary_source = period_cf.rename(columns={
        '입금액': '입금 누적액',
        '출금액': '출금 누적액',
        '순입출금액': '순입출금 누적액',
    })
    whose_flow = make_grouped_summary(
        period_summary_source,
        ordered_group_dims,
        selected_column_dim,
        ['입금 누적액', '출금 누적액', '순입출금 누적액'],
    )
    st.dataframe(
        whose_flow.style.format(summary_metric_format(
            whose_flow,
            ['입금 누적액', '출금 누적액', '순입출금 누적액'],
        )),
        use_container_width=True,
        hide_index=True,
    )

    # Year/month cumulative summary uses the same selected dimensions/order.
    st.markdown('##### 연도·월별 누적 입출금')
    if period_cf.empty:
      monthly_summary = make_grouped_summary(
          period_cf,
          ordered_group_dims,
          selected_column_dim,
          ['입금액', '출금액', '순입출금액', '누적 순입출금액'],
      )
    elif 'month' in summary_group_dims:
      cumulative_group_dims = [
          key for key in summary_group_dims if key not in ('year', 'month')
      ]
      monthly_group_keys = list(dict.fromkeys(
          ['year'] + cumulative_group_dims + ['month']
      ))
      monthly_summary_source = (
          summary_cf[summary_cf['year'].isin(selected_year_values)]
          .groupby(monthly_group_keys, dropna=False)
          .agg(
              입금액=('입금액', 'sum'),
              출금액=('출금액', 'sum'),
              순입출금액=('순입출금액', 'sum'),
          )
          .reset_index()
          .sort_values(monthly_group_keys)
      )
      cumulative_keys = [key for key in monthly_group_keys if key != 'month']
      monthly_summary_source['누적 순입출금액'] = monthly_summary_source.groupby(
          cumulative_keys, dropna=False
      )['순입출금액'].cumsum()
      monthly_summary_source = monthly_summary_source[
          monthly_summary_source['month'].isin(selected_month_values)
      ]
      monthly_summary_source = (
          monthly_summary_source.groupby(summary_group_dims, dropna=False)
          [['입금액', '출금액', '순입출금액', '누적 순입출금액']]
          .sum()
          .reset_index()
      )
      monthly_summary = make_grouped_summary(
          monthly_summary_source,
          ordered_group_dims,
          selected_column_dim,
          ['입금액', '출금액', '순입출금액', '누적 순입출금액'],
      )
    else:
      monthly_summary_source = period_cf.copy()
      monthly_summary_source['누적 순입출금액'] = (
          monthly_summary_source['순입출금액']
      )
      monthly_summary = make_grouped_summary(
          monthly_summary_source,
          ordered_group_dims,
          selected_column_dim,
          ['입금액', '출금액', '순입출금액', '누적 순입출금액'],
      )
    monthly_month_column = (
        ('행 레이블', '월')
        if isinstance(monthly_summary.columns, pd.MultiIndex) else '월'
    )
    if monthly_month_column in monthly_summary.columns:
      monthly_summary[monthly_month_column] = monthly_summary[
          monthly_month_column
      ].map(
          lambda month: f'{int(month)}월' if pd.notna(month) and str(month).strip() else month
      )
    st.dataframe(
        monthly_summary.style.format(summary_metric_format(
            monthly_summary,
            ['입금액', '출금액', '순입출금액', '누적 순입출금액'],
        )),
        use_container_width=True,
        hide_index=True,
    )

    st.markdown('##### WHOSE 선택 후 계좌별 입출금 및 전체 원금')
    owner_options = sorted(set(
        (principal_rows['whose'].dropna().astype(str).tolist()
         if not principal_rows.empty else [])
        + (period_cf['whose'].dropna().astype(str).tolist()
           if not period_cf.empty else [])
    ))
    selected_summary_owner = st.selectbox(
        'WHOSE 선택',
        options=['전체'] + owner_options,
        key='cash_flow_summary_owner',
    )
    if selected_summary_owner == '전체':
      account_summary_source = principal_rows.copy()
    else:
      account_summary_source = principal_rows[
          principal_rows['whose'] == selected_summary_owner
      ].copy() if not principal_rows.empty else pd.DataFrame()

    if account_summary_source.empty:
      st.info('선택한 WHOSE에 표시할 계좌가 없습니다.')
    else:
      account_flow = (
          period_cf.groupby('_acc_norm', dropna=False)
          .agg(
              입금누적액=('입금액', 'sum'),
              출금누적액=('출금액', 'sum'),
              순입출금누적액=('순입출금액', 'sum'),
          )
      ) if not period_cf.empty else pd.DataFrame()
      account_summary_source['입금 누적액'] = account_summary_source[
          'account_num_norm'
      ].map(account_flow['입금누적액'] if not account_flow.empty else {}).fillna(0.0)
      account_summary_source['출금 누적액'] = account_summary_source[
          'account_num_norm'
      ].map(account_flow['출금누적액'] if not account_flow.empty else {}).fillna(0.0)
      account_summary_source['순입출금 누적액'] = account_summary_source[
          'account_num_norm'
      ].map(account_flow['순입출금누적액'] if not account_flow.empty else {}).fillna(0.0)
      account_summary_source = account_summary_source.rename(columns={
          'whose': 'WHOSE', 'account_num': '계좌번호', 'broker': '증권사',
          'account_type': '계좌유형', '최초 원금': '최초 원금',
          '전체 기간 순입출금': '전체 기간 순입출금', '전체 원금': '전체 원금',
      })
      account_summary_source = account_summary_source[[
          'WHOSE', '증권사', '계좌번호', '계좌유형', '입금 누적액',
          '출금 누적액', '순입출금 누적액', '최초 원금',
          '전체 기간 순입출금', '전체 원금',
      ]].sort_values(['WHOSE', '증권사', '계좌번호'])
      total_account_row = {'WHOSE': '전체 합산', '증권사': '', '계좌번호': '', '계좌유형': ''}
      for amount_col in account_summary_source.select_dtypes(include='number').columns:
        total_account_row[amount_col] = account_summary_source[amount_col].sum()
      account_summary_source = pd.concat(
          [account_summary_source, pd.DataFrame([total_account_row])],
          ignore_index=True,
      )
      st.dataframe(
          account_summary_source.style.format({
              col: '₩{:,.0f}' for col in
              [
                  '입금 누적액', '출금 누적액', '순입출금 누적액',
                  '최초 원금', '전체 기간 순입출금', '전체 원금',
              ]
          }),
          use_container_width=True,
          hide_index=True,
      )

    st.write('---')

    if cf_df.empty:
      st.info('등록된 입출금 내역이 없습니다.')
    else:
      # cash_flow 데이터에 메타데이터 결합
      cf_df['_acc_norm'] = cf_df['account_num'].map(normalize_account_num)
      cf_df['whose'] = cf_df['_acc_norm'].map(lambda x: acc_meta_map.get(x, {}).get('whose', '미지정'))
      cf_df['broker'] = cf_df['_acc_norm'].map(lambda x: acc_meta_map.get(x, {}).get('broker', '증권사미지정'))
      cf_df['account_type_detail'] = cf_df['_acc_norm'].map(lambda x: acc_meta_map.get(x, {}).get('account_type', '일반'))
      cf_df['account_type_group'] = cf_df['_acc_norm'].map(lambda x: acc_meta_map.get(x, {}).get('account_type_group', '일반'))
      cf_df['account_label'] = cf_df['_acc_norm'].map(lambda x: acc_meta_map.get(x, {}).get('label', str(x)))

      cf_df['dt'] = pd.to_datetime(cf_df['trans_date'], errors='coerce')
      cf_df['year'] = cf_df['dt'].dt.year
      cf_df['month'] = cf_df['dt'].dt.month
      cf_df['amount_clean'] = cf_df['amount'].map(parse_cash_flow_amount)

      # 필터 옵션 생성
      whose_filter_opts = sorted([w for w in cf_df['whose'].dropna().unique() if w != '미지정'])
      if '미지정' in cf_df['whose'].values:
        whose_filter_opts.append('미지정')
      type_filter_opts = ['연금', '일반']
      acc_filter_opts = sorted(list(set(cf_df['account_label'].dropna().unique())))
      year_filter_opts = sorted([int(y) for y in cf_df['year'].dropna().unique() if pd.notna(y)], reverse=True)
      month_filter_opts = list(range(1, 13))

      cash_flow_filter_options = {
          'cf_flt_whose': whose_filter_opts,
          'cf_flt_type': type_filter_opts,
          'cf_flt_accs': acc_filter_opts,
          'cf_flt_years': year_filter_opts,
          'cf_flt_months': month_filter_opts,
      }
      for key, options in cash_flow_filter_options.items():
        st.session_state[key] = [
            value
            for value in st.session_state.get(key, [])
            if value in options
        ]

      st.markdown('##### 🔍 입출금 내역 다중 필터링 (필터 미선택 시 전체 표시)')
      flt_c1, flt_c2, flt_c3, flt_c4, flt_c5 = st.columns(5)
      with flt_c1:
        sel_cf_whose = st.multiselect('👤 WHOSE별', options=whose_filter_opts, default=[], key='cf_flt_whose', help='미선택 시 전체 대상')
      with flt_c2:
        sel_cf_type = st.multiselect('📋 계좌유형별 (연금/일반)', options=type_filter_opts, default=[], key='cf_flt_type', help='미선택 시 전체 대상')
      with flt_c3:
        sel_cf_accs = st.multiselect('🏦 계좌별', options=acc_filter_opts, default=[], key='cf_flt_accs', help='미선택 시 전체 대상')
      with flt_c4:
        sel_cf_years = st.multiselect('📅 연도별', options=year_filter_opts, default=[], key='cf_flt_years', help='미선택 시 전체 대상')
      with flt_c5:
        sel_cf_months = st.multiselect('🗓️ 월별', options=month_filter_opts, format_func=lambda m: f'{m}월', default=[], key='cf_flt_months', help='미선택 시 전체 대상')

      # 필터 적용 (미선택 시 전체 통과)
      filtered_cf = cf_df.copy()
      if sel_cf_whose:
        filtered_cf = filtered_cf[filtered_cf['whose'].isin(sel_cf_whose)]
      if sel_cf_type:
        filtered_cf = filtered_cf[filtered_cf['account_type_group'].isin(sel_cf_type)]
      if sel_cf_accs:
        filtered_cf = filtered_cf[filtered_cf['account_label'].isin(sel_cf_accs)]
      if sel_cf_years:
        filtered_cf = filtered_cf[filtered_cf['year'].isin(sel_cf_years)]
      if sel_cf_months:
        filtered_cf = filtered_cf[filtered_cf['month'].isin(sel_cf_months)]

      # 요약 메트릭
      dep_sum = filtered_cf.loc[filtered_cf['flow_type'].map(normalize_cash_flow_type) == '입금', 'amount_clean'].sum()
      wth_sum = filtered_cf.loc[filtered_cf['flow_type'].map(normalize_cash_flow_type) == '출금', 'amount_clean'].sum()
      net_sum = dep_sum - wth_sum

      sm1, sm2, sm3, sm4 = st.columns(4)
      sm1.metric('조회 내역', f'{len(filtered_cf):,}건')
      sm2.metric('총 입금액', f'₩{dep_sum:,.0f}')
      sm3.metric('총 출금액', f'₩{wth_sum:,.0f}')
      sm4.metric('순입금액 (입금-출금)', f'₩{net_sum:,.0f}', delta=f'₩{net_sum:,.0f}' if net_sum != 0 else None)

      st.write('---')
      st.markdown('##### 📝 입출금 내역 웹 직접 수정 (Data Editor)')
      st.caption(
          '💡 테이블 셀을 더블클릭하여 **거래일자, 계좌번호, 구분(입금/출금), 금액, 비고**를 웹에서 직접 수정할 수 있습니다. '
          '하단 빈 행에 입력하여 신규 추가하거나, 행을 선택(체크) 후 Delete 키로 삭제할 수 있습니다. '
          '수정 후 아래 **[💾 웹 수정사항 데이터베이스에 일괄 반영]** 버튼을 반드시 클릭해 주세요.'
      )

      editor_df = filtered_cf[['id', 'trans_date', 'whose', 'account_type_group', 'broker', 'account_num', 'flow_type', 'amount_clean', 'note']].copy()
      editor_df = editor_df.rename(columns={
          'amount_clean': 'amount',
          'account_type_group': '계좌유형'
      })

      # 선택 가능한 모든 계좌번호 목록
      all_possible_acc_nums = sorted(list(set(registered_acc_nums).union(set(cf_df['account_num'].astype(str)))))

      edited_cf = st.data_editor(
          editor_df,
          key='cash_flow_data_editor',
          use_container_width=True,
          num_rows='dynamic',
          disabled=['id', 'whose', '계좌유형', 'broker'],
          column_config={
              'id': st.column_config.NumberColumn('ID', help='고유 식별자 (수정 불가)', disabled=True),
              'trans_date': st.column_config.TextColumn('거래일자 (YYYY-MM-DD)', required=True),
              'whose': st.column_config.TextColumn('WHOSE (참조)'),
              '계좌유형': st.column_config.TextColumn('계좌유형 (참조)'),
              'broker': st.column_config.TextColumn('증권사 (참조)'),
              'account_num': st.column_config.SelectboxColumn('계좌번호', options=all_possible_acc_nums, required=True),
              'flow_type': st.column_config.SelectboxColumn('구분', options=['입금', '출금'], required=True),
              'amount': st.column_config.NumberColumn('금액 (KRW ₩)', format='₩%,.0f', required=True),
              'note': st.column_config.TextColumn('비고'),
          }
      )

      btn_cf_col1, btn_cf_col2 = st.columns([3, 2])
      with btn_cf_col1:
        if st.button('💾 웹 수정사항 데이터베이스에 일괄 반영', type='primary'):
          orig_cf_ids = set(filtered_cf['id'].dropna().astype(int))
          current_cf_ids = set(pd.to_numeric(edited_cf['id'], errors='coerce').dropna().astype(int))
          deleted_cf_ids = orig_cf_ids - current_cf_ids

          conn = get_connection()
          c = conn.cursor()
          # 삭제된 행 처리
          for del_id in deleted_cf_ids:
            c.execute('DELETE FROM cash_flow WHERE id = ?', (del_id,))

          # 수정 및 추가 행 처리
          for _, e_row in edited_cf.iterrows():
            raw_id = e_row.get('id')
            row_id = int(raw_id) if pd.notna(raw_id) and str(raw_id).strip() != '' and str(raw_id).strip().isdigit() else None
            t_date = str(e_row.get('trans_date', '')).strip()
            acc = str(e_row.get('account_num', '')).strip()
            f_type = normalize_cash_flow_type(e_row.get('flow_type', ''))
            amt = parse_cash_flow_amount(e_row.get('amount', 0))
            note = str(e_row.get('note', '')).strip() if pd.notna(e_row.get('note')) else ''

            if not t_date or not acc or not f_type or pd.isna(amt):
              continue

            if row_id and row_id in orig_cf_ids:
              c.execute(
                  'UPDATE cash_flow SET trans_date=?, account_num=?, flow_type=?, amount=?, note=? WHERE id=?',
                  (t_date, acc, f_type, amt, note, row_id)
              )
            else:
              c.execute(
                  'INSERT INTO cash_flow (trans_date, account_num, flow_type, amount, note) VALUES (?, ?, ?, ?, ?)',
                  (t_date, acc, f_type, amt, note)
              )
          conn.commit()
          conn.close()
          st.success('✅ 모든 입출금 내역 수정/추가/삭제 사항이 데이터베이스에 저장되었습니다!')
          st.rerun()

      with btn_cf_col2:
        if not filtered_cf.empty:
          del_target_id = st.selectbox(
              '특정 ID 내역 바로 삭제',
              options=filtered_cf['id'].astype(int).tolist(),
              format_func=lambda rid: f"ID {rid} | {filtered_cf.loc[filtered_cf['id']==rid, 'trans_date'].iloc[0]} | {filtered_cf.loc[filtered_cf['id']==rid, 'flow_type'].iloc[0]} | ₩{filtered_cf.loc[filtered_cf['id']==rid, 'amount_clean'].iloc[0]:,.0f} ({filtered_cf.loc[filtered_cf['id']==rid, 'account_num'].iloc[0]})",
              key='cf_direct_del_selector'
          )
          if st.button('🗑️ 선택한 ID 삭제'):
            conn = get_connection()
            c = conn.cursor()
            c.execute('DELETE FROM cash_flow WHERE id = ?', (int(del_target_id),))
            conn.commit()
            conn.close()
            st.success(f'ID {del_target_id} 입출금 내역이 삭제되었습니다.')
            st.rerun()

  with tab3:
    st.subheader('BJ 계좌별 2025년 12월 31일 최종 평가금액')
    st.caption(
        '입력한 금액은 BJ 계좌의 올해 누적 평가손익 기준으로만 사용됩니다. '
        'SH 계좌와 Category 4·보유 항목별 집계에는 적용되지 않습니다. '
        '0원은 미등록으로 처리됩니다.'
    )
    conn = get_connection()
    baseline_accounts = pd.read_sql(
        'SELECT DISTINCT broker, account_num, whose FROM portfolio', conn
    )
    existing_year_end_values = pd.read_sql(
        'SELECT account_num, baseline_amount FROM account_year_end_value', conn
    )
    conn.close()

    baseline_accounts = baseline_accounts.drop_duplicates(
        subset=['account_num']
    ).copy()
    baseline_accounts['account_num'] = baseline_accounts['account_num'].astype(str)
    baseline_accounts['resolved_whose'] = baseline_accounts.apply(
        lambda row: resolve_account_whose(
            row['account_num'], row['whose'], row['broker'], alias_map
        ),
        axis=1,
    )
    baseline_accounts = baseline_accounts[
        baseline_accounts['resolved_whose'] == 'BJ'
    ]
    baseline_values = dict(zip(
        existing_year_end_values['account_num'].astype(str),
        existing_year_end_values['baseline_amount'],
    ))

    if baseline_accounts.empty:
      st.info('등록된 BJ 계좌가 없습니다.')
    else:
      with st.container():
        account_values = {}
        for _, row in baseline_accounts.iterrows():
          account_num = row['account_num']
          broker = row['broker'] if pd.notna(row['broker']) else '증권사 미지정'
          alias = alias_map.get(account_num, '')
          account_label = (
              f'[{broker}] {account_num} ({alias})' if alias
              else f'[{broker}] {account_num}'
          )
          account_values[account_num] = (
              broker,
              st.number_input(
                  f'{account_label} 평가금액 (KRW ₩)',
                  min_value=0.0,
                  value=float(baseline_values.get(account_num, 0.0)),
                  step=100000.0,
                  format='%.0f',
                  key=f'bj_year_end_value_{account_num}',
              ),
          )

        save_year_end_values = st.button('💾 BJ 기준 평가액 저장')
        if save_year_end_values:
          conn = get_connection()
          cursor = conn.cursor()
          for account_num, (broker, amount) in account_values.items():
            if amount == 0:
              cursor.execute(
                  'DELETE FROM account_year_end_value WHERE account_num = ?',
                  (account_num,),
              )
            else:
              cursor.execute(
                  '''INSERT OR REPLACE INTO account_year_end_value
                     (account_num, broker, baseline_date, baseline_amount)
                     VALUES (?, ?, ?, ?)''',
                  (
                      account_num,
                      broker,
                      BJ_YEAR_END_BASELINE_DATE,
                      amount,
                  ),
              )
          conn.commit()
          conn.close()
          st.success('BJ 계좌별 2025년 말 평가금액을 저장했습니다.')
          st.rerun()

# -----------------------------------------------------------------------------
# 메뉴 5: 등록 데이터 조회 및 웹 수정
# -----------------------------------------------------------------------------
elif menu == '등록 데이터 조회 및 웹 수정':
  st.header('📝 데이터베이스 상세 조회 및 수정')

  conn = get_connection()
  pf_full = pd.read_sql('SELECT * FROM portfolio', conn)
  conn.close()

  if pf_full.empty:
    st.warning('등록된 포트폴리오 데이터가 없습니다.')
  else:
    st.subheader('📌 보유 포트폴리오 수정 (Data Editor)')
    dates = sorted(pf_full['record_date'].dropna().unique(), reverse=True)
    sel_date = st.selectbox('조회 및 수정할 기준일자 선택', options=dates)

    filtered_edit_df = pf_full[pf_full['record_date'] == sel_date].copy()

    edited_df = st.data_editor(
        filtered_edit_df,
        num_rows='dynamic',
        use_container_width=True,
        key='portfolio_editor',
    )

    if st.button('💾 수정 사항 데이터베이스에 반영'):
      conn = get_connection()
      c = conn.cursor()
      c.execute('DELETE FROM portfolio WHERE record_date = ?', (sel_date,))
      conn.commit()
      conn.close()

      save_cols = [c for c in edited_df.columns if c != 'id']
      to_save = edited_df[save_cols].copy()

      conn = get_connection()
      to_save.to_sql('portfolio', conn, if_exists='append', index=False)
      conn.commit()
      conn.close()

      # 수정된 포트폴리오의 분류 항목을 기존 DB 전체에도 일괄 동기화
      sync_latest_categories_to_portfolio()

      st.success('데이터베이스 수정 사항이 성공적으로 업데이트되었습니다!')
      st.rerun()

# -----------------------------------------------------------------------------
# 메뉴 6: 데이터 백업 및 복구
# -----------------------------------------------------------------------------
elif menu == '데이터 백업 및 복구':
  st.header('💾 DB 데이터 백업 및 복구')

  st.info('💡 백업 파일에는 포트폴리오 내역, 최초 원금, BJ 계좌별 2025년 말 평가액, 입출금 기록, 계좌 별칭 및 **종목 분류 마스터 정보(item_category)**가 모두 포함되어 함께 백업 및 복원됩니다.')
  st.subheader('📤 데이터베이스 파일 백업 (다운로드)')
  if os.path.exists(DB_FILE):
    with open(DB_FILE, 'rb') as f:
      db_bytes = f.read()

    st.download_button(
        label='💾 SQLite DB 파일 백업 다운로드 (.db)',
        data=db_bytes,
        file_name=f"asset_tracker_backup_{datetime.now().strftime('%Y%m%d_%H%M%S')}.db",
        mime='application/octet-stream',
    )
  else:
    st.error('데이터베이스 파일이 존재하지 않습니다.')

  st.write('---')
  st.subheader('📥 데이터베이스 파일 복구 (업로드)')
  uploaded_db = st.file_uploader(
      '복구할 SQLite DB 파일(.db)을 선택하세요', type=['db']
  )

  if uploaded_db is not None:
    if st.button('⚠️ DB 파일 덮어쓰기 복구 실행'):
      try:
        with open(DB_FILE, 'wb') as f:
          f.write(uploaded_db.getbuffer())
        st.success('데이터베이스 복구가 성공적으로 완료되었습니다! 페이지를 새로고침 해주세요.')
        st.rerun()
      except Exception as e:
        st.error(f'DB 복구 작업 실패: {e}')
