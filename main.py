from fastapi import FastAPI, Request
from NorenRestApiPy.NorenApi import NorenApi
import pyotp
import logging
import threading
import os

logging.basicConfig(level=logging.INFO)
app = FastAPI()

# ==========================================
# 1. SHOOONYA API CONNECTION
# ==========================================
shoonya = NorenApi(
    host='https://api.shoonya.com/NorenWClientTP/',
    websocket='wss://api.shoonya.com/NorenWSTP/'
)

# Environment variables for security (Set these in your cloud host)
UID = os.getenv("SHOONYA_UID", "YOUR_USER_ID")
PWD = os.getenv("SHOONYA_PWD", "YOUR_PASSWORD")
TOTP_SECRET = os.getenv("SHOONYA_TOTP", "YOUR_TOTP_SECRET_KEY")
APP_KEY = os.getenv("SHOONYA_APP_KEY", "YOUR_APP_KEY")
VENDOR_CODE = os.getenv("SHOONYA_VC", "FINVASIA") # Usually FINVASIA

def login_to_shoonya():
    try:
        totp = pyotp.TOTP(TOTP_SECRET)
        imei = os.getenv("SHOONYA_IMEI", "123456789012345") 
        
        logging.info(f"Attempting login for User: {UID}")
        
        response = shoonya.login(
            userid=UID,
            password=PWD,
            twoFA=totp.now(),
            vendor_code=VENDOR_CODE,
            api_secret=APP_KEY,
            imei=imei
        )
        
        if response and response.get('stat') == 'Ok':
            logging.info("✅ Shoonya Login Successful!")
        else:
            logging.error(f"❌ Shoonya Login Failed. Response: {response}")
    except Exception as e:
        logging.error(f"Login Exception: {e}")
        logging.error("Check your SHOONYA_UID, SHOONYA_PWD, and SHOONYA_APP_KEY in Render Environment variables.")

# Run login on startup
login_to_shoonya()

# ==========================================
# 2. DYNAMIC TOP 6 LEADERBOARD
# ==========================================
class PatternLeaderboard:
    def __init__(self):
        self.stats = {}
        self.lock = threading.Lock()

    def update_pattern(self, pattern_name: str, win_pct: float, ev_r: float):
        with self.lock:
            self.stats[pattern_name] = {'win_pct': win_pct, 'ev_r': ev_r}
            logging.info(f"📊 Leaderboard Updated: {pattern_name} | Win%: {win_pct} | EV R: {ev_r}")

    def get_top_patterns(self, top_n=6):
        with self.lock:
            if not self.stats: return []
            # Sort by Win% first, then EV R
            sorted_patterns = sorted(
                self.stats.items(), 
                key=lambda x: (x[1]['win_pct'], x[1]['ev_r']), 
                reverse=True
            )
            return [p[0] for p in sorted_patterns[:top_n]]

leaderboard = PatternLeaderboard()

# ==========================================
# 3. NATGASMINI OPTION MAPPING
# ==========================================
def get_natgasmini_option_token(spot_price, side):
    # NATGASMINI strikes are in multiples of 10. Buy slightly ITM.
    base_strike = round(spot_price / 10) * 10 
    strike = base_strike - 10 if side == 'long' else base_strike + 10 
    option_type = 'CE' if side == 'long' else 'PE'
    
    # You must fetch the current active expiry dynamically in production.
    # For now, update this string to the current week's expiry (e.g., "12DEC26")
    current_expiry = "12DEC26" 
    search_symbol = f"NATGASMINI {current_expiry} {strike} {option_type}"
    
    search_result = shoonya.searchscrip(exchange='MCX', searchtext=search_symbol)
    if search_result and 'values' in search_result:
        return search_result['values'][0]['token']
    return None

# ==========================================
# 4. WEBHOOK RECEIVER & EXECUTION
# ==========================================
@app.post("/webhook/shoonya")
async def tradingview_webhook(request: Request):
    try:
        payload = await request.json()
        logging.info(f"📥 Received Alert: {payload}")
        
        event = payload.get('event')
        pattern_name = payload.get('pattern', 'Unknown')
        side = payload.get('side')       
        entry_price = float(payload.get('entry', 0))
        
        # Extract metrics injected by Pine Script
        win_pct = float(payload.get('win_pct', 0))
        ev_r = float(payload.get('ev_r', 0))
        
        # --- ACTION 1: UPDATE LEADERBOARD ---
        if win_pct > 0 or ev_r != 0:
            leaderboard.update_pattern(pattern_name, win_pct, ev_r)
        
        # --- ACTION 2: EXECUTE TRADE (Only on Entry) ---
        if event != 'entry':
            return {"status": "ignored", "reason": "Not an entry event"}

        # --- THE TOP 6 FILTER ---
        top_6 = leaderboard.get_top_patterns(top_n=6)
        logging.info(f"🏆 Current Top 6 Patterns: {top_6}")
        
        if pattern_name not in top_6:
            logging.warning(f"🚫 Trade REJECTED: '{pattern_name}' is not in the Top 6.")
            return {"status": "rejected", "reason": "Pattern not in Top 6"}

        # --- EXECUTE ON SHOOONYA ---
        option_token = get_natgasmini_option_token(entry_price, side)
        if not option_token:
            return {"status": "error", "reason": "Option token not found"}

        order = shoonya.place_order(
            buy_or_sell='B',
            product_type='M',       # M = Intraday/Margin
            exchange='MCX',         
            tradingsymbol=option_token,
            quantity=1000,          # NATGASMINI Lot Size
            discloseqty=0,
            price_type='MKT',       # Market Order
            price=0,
            trigger_price=0,
            retention='DAY',
            remarks='Harmonic_Top6_Auto'
        )
        
        logging.info(f"✅ Order Placed for {pattern_name}: {order}")
        return {"status": "success", "order": order}

    except Exception as e:
        logging.error(f"❌ Webhook Error: {str(e)}")
        return {"status": "error", "message": str(e)}
