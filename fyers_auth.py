import streamlit as st
from fyers_apiv3 import fyersModel

def init_session():
    """Initialize the Fyers Session Model."""
    try:
        # Streamlit Cloud secrets can be tricky. This safely checks both nested [fyers] config and flat top-level config.
        config = st.secrets.get("fyers", st.secrets)
        
        # Support both uppercase and lowercase keys just in case
        client_id = config.get("client_id", config.get("FYERS_CLIENT_ID", st.secrets.get("client_id", st.secrets.get("FYERS_CLIENT_ID"))))
        secret_key = config.get("secret_key", config.get("FYERS_SECRET_KEY", st.secrets.get("secret_key", st.secrets.get("FYERS_SECRET_KEY"))))
        redirect_uri = config.get("redirect_url", config.get("FYERS_REDIRECT_URI", st.secrets.get("redirect_url", st.secrets.get("FYERS_REDIRECT_URI"))))
        
        if not client_id or not secret_key or not redirect_uri:
            raise KeyError("Missing one or more required keys: client_id, secret_key, redirect_url")
            
    except Exception as e:
        st.error(f"Missing configuration in st.secrets. Please check the Secrets settings in Streamlit Cloud: {e}")
        st.stop()
        
    session = fyersModel.SessionModel(
        client_id=client_id,
        secret_key=secret_key,
        redirect_uri=redirect_uri,
        response_type="code",
        grant_type="authorization_code"
    )
    return session

def get_login_url():
    """Get the Fyers login URL."""
    session = init_session()
    return session.generate_authcode()

def generate_token(auth_code):
    """Generate access token using the auth code."""
    session = init_session()
    session.set_token(auth_code)
    response = session.generate_token()
    return response

def get_fyers_client():
    """
    Returns an authenticated FyersModel client if token is available in session state.
    Otherwise returns None.
    """
    if "access_token" in st.session_state:
        client_id = st.secrets["FYERS_CLIENT_ID"]
        return fyersModel.FyersModel(
            client_id=client_id,
            token=st.session_state["access_token"],
            is_async=False,
            log_path=""
        )
    return None

def render_auth_ui():
    """
    Streamlit UI for Fyers Authentication Flow.
    Returns the access token if successfully authenticated, otherwise None.
    """
    st.header("🔑 Fyers Authentication")
    
    # Check if we already have an access token in session state
    if "access_token" in st.session_state:
        st.success("Successfully authenticated with Fyers!")
        return st.session_state["access_token"]
        
    # Check if auth_code is present in URL (Redirected from Fyers login)
    query_params = st.query_params
    
    if "auth_code" in query_params:
        auth_code = query_params["auth_code"]
        st.info("Auth code found, generating token...")
        
        response = generate_token(auth_code)
        
        if response.get("s") == "ok":
            st.session_state["access_token"] = response["access_token"]
            st.success("Token generated successfully!")
            # Clear query params to clean up URL
            st.query_params.clear()
            st.rerun()
        else:
            st.error(f"Failed to generate token: {response.get('message', 'Unknown Error')}")
            
    else:
        st.warning("You are not authenticated.")
        login_url = get_login_url()
        st.markdown(f"**[Click here to login and authorize Fyers]({login_url})**")
        
        st.divider()
        st.subheader("Manual Auth Code Entry")
        st.write("If you were redirected to a different page, copy the `auth_code` from the URL and paste it below:")
        manual_code = st.text_input("Auth Code", key="manual_code")
        
        if st.button("Submit Auth Code") and manual_code:
            response = generate_token(manual_code.strip())
            
            if response.get("s") == "ok":
                st.session_state["access_token"] = response["access_token"]
                st.success("Token generated successfully!")
                st.rerun()
            else:
                st.error(f"Failed to generate token: {response.get('message', 'Unknown Error')}")
        
    return None

if __name__ == "__main__":
    st.set_page_config(page_title="Fyers Auth Test", layout="centered")
    access_token = render_auth_ui()
    
    if access_token:
        st.write("Your Access Token (Do not share):")
        st.code(access_token)
        
        client = get_fyers_client()
        if client:
            profile = client.get_profile()
            if profile.get('s') == 'ok':
                st.write(f"Welcome, {profile['data']['name']}!")
                
                st.divider()
                
                st.sidebar.header("Scanner Settings")
                auto_refresh = st.sidebar.toggle("Auto-Refresh (5 mins)")
                
                run_scanner_btn = st.button("Run Full Wyckoff Scanner", type="primary")
                
                if run_scanner_btn or auto_refresh:
                    import scanner
                    import time
                    # limit=50 scans only the first 50 stocks by default so it doesn't take 5 minutes
                    # The user can change this later to limit=None to scan all 500.
                    with st.spinner("Running HTF & LTF Scanners (Multithreaded)..."):
                        htf_df, jac_df = scanner.run_full_scanner(client, limit=None) 
                    
                    tab1, tab2 = st.tabs(["📈 HTF Trending Watchlist", "🚀 Wyckoff JAC Alerts"])
                    
                    with tab1:
                        if not htf_df.empty:
                            st.success(f"Found {len(htf_df)} stocks matching the HTF Filter!")
                            st.dataframe(htf_df, use_container_width=True, hide_index=True)
                        else:
                            st.info("No stocks currently match the HTF filter criteria.")
                            
                    with tab2:
                        if not jac_df.empty:
                            st.success(f"🔥 Found {len(jac_df)} stocks triggering a JAC Breakout!")
                            st.dataframe(jac_df, use_container_width=True, hide_index=True)
                            
                            # Play Alert Sound if there is a Grade A setup
                            if 'Grade A (High Confidence)' in jac_df['Setup Grade'].values:
                                import streamlit.components.v1 as components
                                components.html(
                                    """
                                    <script>
                                    const audioCtx = new (window.AudioContext || window.webkitAudioContext)();
                                    const oscillator = audioCtx.createOscillator();
                                    oscillator.type = "sine";
                                    oscillator.frequency.setValueAtTime(800, audioCtx.currentTime);
                                    oscillator.connect(audioCtx.destination);
                                    oscillator.start();
                                    oscillator.stop(audioCtx.currentTime + 0.3);
                                    </script>
                                    """,
                                    height=0
                                )
                        else:
                            st.info("No stocks triggered a JAC breakout at this time.")
                            
                    if auto_refresh:
                        st.sidebar.info("⏳ Auto-refresh is ON. Next scan in 5 minutes...")
                        time.sleep(300)
                        st.rerun()
            else:
                st.error("Failed to fetch profile info.")
