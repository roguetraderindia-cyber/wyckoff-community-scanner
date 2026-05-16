import pandas as pd
import datetime
from datetime import timedelta
import time
import requests
import io
import streamlit as st
import concurrent.futures
def get_nifty_500_symbols():
    """Fetches the official Nifty 500 constituent list from NSE."""
    try:
        url = "https://archives.nseindia.com/content/indices/ind_nifty500list.csv"
        headers = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36'
        }
        r = requests.get(url, headers=headers, timeout=10)
        
        if r.status_code == 200:
            df = pd.read_csv(io.StringIO(r.text))
            # Format to Fyers symbol format: NSE:SYMBOL-EQ
            symbols = ["NSE:" + str(symbol).strip() + "-EQ" for symbol in df['Symbol']]
            return symbols
        else:
            st.error(f"Failed to fetch Nifty 500. Status Code: {r.status_code}")
            return default_nifty_symbols()
    except Exception as e:
        st.error(f"Error fetching Nifty 500: {e}")
        return default_nifty_symbols()

def default_nifty_symbols():
    """Fallback symbols if NSE site is unreachable."""
    return ["NSE:RELIANCE-EQ", "NSE:TCS-EQ", "NSE:HDFCBANK-EQ", "NSE:INFY-EQ", "NSE:ICICIBANK-EQ"]

def fetch_historical_data(client, symbol):
    """Fetches the last ~250 trading days of data for a symbol."""
    end_date = datetime.date.today()
    start_date = end_date - timedelta(days=365) # 1 calendar year gives ~250 trading sessions
    
    data = {
        "symbol": symbol,
        "resolution": "D",
        "date_format": "1",
        "range_from": start_date.strftime("%Y-%m-%d"),
        "range_to": end_date.strftime("%Y-%m-%d"),
        "cont_flag": "1"
    }
    
    try:
        response = client.history(data=data)
        if response and response.get("s") == "ok":
            candles = response.get("candles", [])
            if not candles:
                return None
                
            # Fyers candle format: [epoch_time, open, high, low, close, volume]
            df = pd.DataFrame(candles, columns=['timestamp', 'open', 'high', 'low', 'close', 'volume'])
            df['date'] = pd.to_datetime(df['timestamp'], unit='s')
            df.set_index('date', inplace=True)
            return df
    except Exception as e:
        pass # Ignore errors for individual stocks to keep scanner moving
        
    return None

def fetch_intraday_data(client, symbol, resolution="15", days=5):
    """Fetches intraday data for the LTF filter."""
    end_date = datetime.date.today()
    # Add an extra day or two just to be safe we have enough candles for the 20-period lookback
    start_date = end_date - timedelta(days=days) 
    
    data = {
        "symbol": symbol,
        "resolution": str(resolution),
        "date_format": "1",
        "range_from": start_date.strftime("%Y-%m-%d"),
        "range_to": end_date.strftime("%Y-%m-%d"),
        "cont_flag": "1"
    }
    
    try:
        response = client.history(data=data)
        if response and response.get("s") == "ok":
            candles = response.get("candles", [])
            if not candles:
                return None
            df = pd.DataFrame(candles, columns=['timestamp', 'open', 'high', 'low', 'close', 'volume'])
            df['date'] = pd.to_datetime(df['timestamp'], unit='s')
            df.set_index('date', inplace=True)
            return df
    except Exception:
        pass
        
    return None

def apply_htf_filter(df):
    """
    Calculates moving averages and applies the 'Quality' HTF rules:
    1. SMA Slope: 200 SMA > 200 SMA 20 days ago
    2. Fan Filter: 20 EMA > 50 EMA > (200 SMA + 1%)
    3. Orderliness: Close > 50 EMA for >= 90% of the last 10 days
    """
    if df is None or len(df) < 225: # Need at least 225 days to safely check 200 SMA 20 days ago
        return False, {}
    
    # Calculate MAs manually with Pandas
    df['20_EMA'] = df['close'].ewm(span=20, adjust=False).mean()
    df['50_EMA'] = df['close'].ewm(span=50, adjust=False).mean()
    df['200_SMA'] = df['close'].rolling(window=200).mean()
    
    latest = df.iloc[-1]
    
    price = latest['close']
    ema_20 = latest['20_EMA']
    ema_50 = latest['50_EMA']
    sma_200 = latest['200_SMA']
    
    # 1. SMA Slope
    sma_200_20_days_ago = df.iloc[-21]['200_SMA']
    if pd.isna(sma_200_20_days_ago) or sma_200 <= sma_200_20_days_ago:
        return False, {}
        
    # 2. Fan Filter
    if not (ema_20 > ema_50 and ema_50 > (sma_200 * 1.01)):
        return False, {}
        
    # 3. Orderliness
    last_10 = df.iloc[-10:]
    days_above_50 = (last_10['close'] > last_10['50_EMA']).sum()
    if days_above_50 < 9:
        return False, {}
        
    if price <= ema_20:
        return False, {}
        
    # 4. Sort by Adherence: calculate consecutive days above 20 EMA
    consecutive_days = 0
    recent_df = df.iloc[-100:] # Search the last 100 days maximum
    for i in range(len(recent_df)-1, -1, -1):
        if recent_df.iloc[i]['close'] > recent_df.iloc[i]['20_EMA']:
            consecutive_days += 1
        else:
            break
            
    dist_from_20_ema = ((price - ema_20) / ema_20) * 100
    
    return True, {
        "Distance from 20 EMA (%)": dist_from_20_ema,
        "Days Above 20 EMA": consecutive_days
    }

def apply_ltf_jac_filter(df_15m):
    """
    1. Identify Consolidation (Phase B): High/Low of last 20 candles (excluding current). 
       Range < 2% -> Consolidating.
    2. Detect JAC (Phase D): 
       - Was consolidating in previous 20 candles.
       - Current Close > 20-candle High.
       - Current Volume > 1.5 * 10-period Average Volume.
    3. Detect Spring (Phase C):
       - Did any of the last 10 candles dip below the older 10-candle low and close back inside within 2 candles?
    """
    if df_15m is None or len(df_15m) < 25:
        return False, {}
        
    # Previous 20 candles (index -21 to -2)
    prev_20 = df_15m.iloc[-21:-1]
    current = df_15m.iloc[-1]
    
    highest_high = prev_20['high'].max()
    lowest_low = prev_20['low'].min()
    
    consolidation_range_pct = ((highest_high - lowest_low) / lowest_low) * 100
    is_consolidating = consolidation_range_pct < 2.0
    
    if not is_consolidating:
        return False, {}
        
    # Phase C: Spring Detection
    older_10 = prev_20.iloc[0:10]
    recent_10 = prev_20.iloc[10:20]
    support_low = older_10['low'].min()
    
    has_spring = False
    for i in range(len(recent_10)):
        candle = recent_10.iloc[i]
        if candle['low'] < support_low:
            # Dipped below support. Did it close back inside?
            if candle['close'] >= support_low:
                has_spring = True
                break
            # Or did the next candle close back inside?
            elif i + 1 < len(recent_10):
                next_candle = recent_10.iloc[i + 1]
                if next_candle['close'] >= support_low:
                    has_spring = True
                    break
    
    # JAC Triggers (Phase D)
    close_breakout = current['close'] > highest_high
    
    # 10-period average volume
    avg_vol_10 = df_15m['volume'].iloc[-11:-1].mean()
    if avg_vol_10 == 0:
        vol_breakout = False
    else:
        vol_breakout = current['volume'] > (1.5 * avg_vol_10)
    
    if close_breakout and vol_breakout:
        setup_grade = "Grade A (High Confidence)" if has_spring else "Grade B"
        return True, {
            "Consolidation Range (%)": consolidation_range_pct,
            "Breakout Vol / Avg Vol": current['volume'] / avg_vol_10,
            "Breakout Price": current['close'],
            "Setup Grade": setup_grade
        }
        
    return False, {}

def process_symbol(client, symbol):
    """Processes a single symbol for both HTF and LTF filters."""
    # 1. Daily HTF Filter
    df_daily = fetch_historical_data(client, symbol)
    if df_daily is None:
        return None
        
    passed_htf, htf_details = apply_htf_filter(df_daily)
    if not passed_htf:
        return None
        
    clean_symbol = symbol.replace("NSE:", "").replace("-EQ", "")
    latest_close = df_daily.iloc[-1]['close']
    
    htf_data = {
        "Symbol": clean_symbol,
        "Current Price": round(latest_close, 2),
        "Distance from 20 EMA (%)": round(htf_details["Distance from 20 EMA (%)"], 2),
        "Days Above 20 EMA": htf_details["Days Above 20 EMA"]
    }
    
    # 2. LTF 15m JAC Filter (Only if HTF passed)
    jac_data = None
    df_15m = fetch_intraday_data(client, symbol, resolution="15", days=5)
    if df_15m is not None:
        passed_jac, jac_details = apply_ltf_jac_filter(df_15m)
        if passed_jac:
            jac_data = {
                "Symbol": clean_symbol,
                "Setup Grade": jac_details["Setup Grade"],
                "Breakout Price": round(jac_details["Breakout Price"], 2),
                "Consolidation Range (%)": round(jac_details["Consolidation Range (%)"], 2),
                "Vol Surge (x)": round(jac_details["Breakout Vol / Avg Vol"], 2)
            }
            
    return htf_data, jac_data

def run_full_scanner(client, limit=None):
    """
    Runs the HTF and LTF scanners over the requested symbol list concurrently.
    """    
    symbols = get_nifty_500_symbols()
    if limit:
        symbols = symbols[:limit]
        
    htf_stocks = []
    jac_stocks = []
    
    progress_bar = st.progress(0)
    status_text = st.empty()
    
    total = len(symbols)
    completed = 0
    
    # Using 20 threads to speed up API calls dramatically
    with concurrent.futures.ThreadPoolExecutor(max_workers=20) as executor:
        futures = {executor.submit(process_symbol, client, symbol): symbol for symbol in symbols}
        
        for future in concurrent.futures.as_completed(futures):
            completed += 1
            # Update progress UI gracefully
            if completed % 5 == 0 or completed == total:
                status_text.text(f"Multithread Scanning... ({completed}/{total})")
                progress_bar.progress(completed / total)
                
            try:
                result = future.result()
                if result is not None:
                    htf_data, jac_data = result
                    htf_stocks.append(htf_data)
                    if jac_data:
                        jac_stocks.append(jac_data)
            except Exception:
                pass
                
    progress_bar.empty()
    status_text.empty()
    
    htf_df = pd.DataFrame(htf_stocks)
    jac_df = pd.DataFrame(jac_stocks)
    
    if not htf_df.empty:
        htf_df = htf_df.sort_values(by="Days Above 20 EMA", ascending=False).reset_index(drop=True)
        
    return htf_df, jac_df
