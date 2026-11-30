# Pure table formatting test, not a Streamlit runtime test.
import sys, types
try:
    import streamlit
except ModuleNotFoundError:
    st=types.ModuleType('streamlit'); components=types.ModuleType('streamlit.components'); v1=types.ModuleType('streamlit.components.v1'); st.components=components; components.v1=v1
    sys.modules.update({'streamlit':st,'streamlit.components':components,'streamlit.components.v1':v1})
from ui import standings_df

# Real Swiss shape: no `position`, no `d`.
rows = [
    {"player_id":"p1","name":"A","team":"X","m":2,"w":2,"l":0,"gf":5,"ga":2,"gd":3,"pts":6,"buchholz":3},
    {"player_id":"p2","name":"B","team":"Y","m":2,"w":1,"l":1,"gf":3,"ga":3,"gd":0,"pts":3,"buchholz":6},
]
df = standings_df(rows)
assert list(df["#"]) == [1, 2]
assert list(df["R"]) == [0, 0]
assert list(df["Pkt"]) == [6, 3]
assert list(df["Bramki"]) == ["5:2", "3:3"]
print("PASS swiss_standings_render_smoke")
