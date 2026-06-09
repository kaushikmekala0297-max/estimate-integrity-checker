import streamlit as st
import pdfplumber
import pandas as pd
import base64
import json
import re
from io import BytesIO

st.set_page_config(
    page_title="Estimate Integrity Checker",
    page_icon="🦷",
    layout="wide",
)

st.title("🦷 Estimate Integrity Checker")
st.caption("3-point validation: Benefits vs Coverage vs Fee Schedule")

# ── helpers ────────────────────────────────────────────────────────────────

def extract_pdf_text(file_bytes: bytes) -> str:
    text_parts = []
    with pdfplumber.open(BytesIO(file_bytes)) as pdf:
        for page in pdf.pages:
            t = page.extract_text()
            if t:
                text_parts.append(t)
    return "\n".join(text_parts)


def fee_schedule_to_text(uploaded_file) -> str | None:
    """Return plain-text for XLSX/CSV fee schedules; None for PDFs (use inline bytes)."""
    name = uploaded_file.name.lower()
    raw = uploaded_file.read()
    uploaded_file.seek(0)
    if name.endswith(".csv"):
        df = pd.read_csv(BytesIO(raw))
        return df.to_string(index=False)
    elif name.endswith(".xlsx") or name.endswith(".xls"):
        df = pd.read_excel(BytesIO(raw))
        return df.to_string(index=False)
    # PDF — caller handles inline bytes
    return None


def make_inline_part(data: bytes, mime: str) -> dict:
    """Gemini inline_data part."""
    return {
        "inline_data": {
            "mime_type": mime,
            "data": base64.standard_b64encode(data).decode(),
        }
    }


def build_prompt(benefits_text: str | None, coverage_text: str | None, fee_text: str | None) -> str:
    def section(label, text):
        return f"---{label}---\n{text}\n" if text else f"---{label}---\n(provided as inline file above)\n"

    return f"""You are a dental billing compliance checker. Compare the three documents below and flag discrepancies.

{section("BENEFITS SUMMARY", benefits_text)}
{section("COVERAGE SUMMARY", coverage_text)}
{section("FEE SCHEDULE", fee_text)}

VALIDATION RULES:

CHECKPOINT 1 — Coverage % vs Benefits %:
- Find every procedure code where both documents state a coverage/coinsurance percentage.
- If the Benefits Summary shows a RANGE (e.g., "40%-60%"), the coverage value is acceptable (no flag) if it falls within that range INCLUSIVE of the endpoints.
- If the Benefits shows a single value, flag ANY difference ≥ 1 percentage point.
- Report exact values from each document and the gap.

CHECKPOINT 2 — Insurance Name Match:
- Extract the insurance/plan name from Benefits Summary, Coverage Summary, and Fee Schedule.
- Only flag if an insurance name is present in both the Fee Schedule AND at least one of Benefits or Coverage, and the names do NOT match (case-insensitive, allow minor abbreviations).
- If the Fee Schedule has no discernible insurance name, this checkpoint passes automatically.

CHECKPOINT 3 — UCR / Fee Schedule Alignment:
- For each procedure code in the Coverage Summary, check if the Fee Schedule lists a fee.
- If a fee exists in the Fee Schedule for that code, it is the source of truth; flag any deviation.
- If no fee schedule was provided, flag: "Fee schedule missing — UCR default may be active."

OUTPUT: Return ONLY valid JSON matching this schema exactly (no markdown fences, no commentary):
{{
  "checkpoint_1": {{
    "status": "PASS",
    "findings": [
      {{"procedure_code": "D2740", "benefits_value": "50%", "coverage_value": "40%", "discrepancy": "10% gap", "note": ""}}
    ],
    "summary": "one-line summary"
  }},
  "checkpoint_2": {{
    "status": "PASS",
    "benefits_insurance": "...",
    "coverage_insurance": "...",
    "fee_schedule_insurance": "...",
    "summary": "one-line summary"
  }},
  "checkpoint_3": {{
    "status": "PASS",
    "findings": [
      {{"procedure_code": "D2740", "coverage_fee": "$1200", "fee_schedule_fee": "$950", "discrepancy": "$250", "note": ""}}
    ],
    "summary": "one-line summary"
  }},
  "overall": "CLEAR",
  "action_recommendation": "one-line action for TC"
}}
"""


def run_check(api_key: str, model: str, parts: list[dict], benefits_text, coverage_text, fee_text) -> dict:
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=api_key)

    prompt_part = {"text": build_prompt(benefits_text, coverage_text, fee_text)}
    all_parts = parts + [prompt_part]

    response = client.models.generate_content(
        model=model,
        contents=[{"role": "user", "parts": all_parts}],
        config=types.GenerateContentConfig(
            temperature=0,
            response_mime_type="application/json",
        ),
    )

    raw = response.text.strip()
    raw = re.sub(r"^```(?:json)?\s*", "", raw)
    raw = re.sub(r"\s*```$", "", raw)
    return json.loads(raw)


def render_status(status: str) -> str:
    if status in ("PASS", "CLEAR"):
        return f"✅ **{status}**"
    return f"🚨 **{status}**"


# ── sidebar ─────────────────────────────────────────────────────────────────

with st.sidebar:
    st.header("Configuration")
    api_key = st.text_input("Google Gemini API Key", type="password",
                            help="Get one at aistudio.google.com")
    model_choice = st.selectbox(
        "Model",
        ["gemini-2.0-flash", "gemini-1.5-flash", "gemini-1.5-pro", "gemini-2.5-pro"],
        index=0,
        help="gemini-2.0-flash has a free tier; gemini-2.5-pro requires billing.",
    )
    st.divider()
    st.markdown("**Supported formats**")
    st.markdown("- Benefits Summary: PDF or image (PNG/JPG)")
    st.markdown("- Coverage Summary: PDF or image(s) (PNG/JPG)")
    st.markdown("- Fee Schedule: PDF, XLSX, or CSV")

# ── uploads ──────────────────────────────────────────────────────────────────

col1, col2, col3 = st.columns(3)

with col1:
    st.subheader("📄 Benefits Summary")
    benefits_file = st.file_uploader(
        "Upload Benefits PDF or image", type=["pdf", "png", "jpg", "jpeg"], key="benefits"
    )

with col2:
    st.subheader("📋 Coverage Summary")
    coverage_files = st.file_uploader(
        "Upload Coverage PDF or image(s)", type=["pdf", "png", "jpg", "jpeg"],
        accept_multiple_files=True, key="coverage"
    )

with col3:
    st.subheader("💰 Fee Schedule")
    fee_file = st.file_uploader(
        "Upload Fee Schedule (PDF, XLSX, or CSV)", type=["pdf", "xlsx", "xls", "csv"], key="fee"
    )

st.divider()

ready = bool(benefits_file and coverage_files and api_key)
run_btn = st.button("▶ Run Integrity Check", type="primary", disabled=not ready)

if not api_key:
    st.info("Enter your Google Gemini API key in the sidebar to enable the check.")

# ── run ───────────────────────────────────────────────────────────────────────

if run_btn:
    parts: list[dict] = []
    benefits_text = None
    coverage_text = None
    fee_text = None

    with st.spinner("Analyzing documents… this may take up to 60 seconds."):

        # Benefits
        b_bytes = benefits_file.read()
        b_name = benefits_file.name.lower()
        if b_name.endswith(".pdf"):
            t = extract_pdf_text(b_bytes)
            if t.strip():
                benefits_text = t
            else:
                parts.append(make_inline_part(b_bytes, "application/pdf"))
        else:
            mime = "image/png" if b_name.endswith(".png") else "image/jpeg"
            parts.append(make_inline_part(b_bytes, mime))

        # Coverage (may be multiple files/screenshots)
        cov_texts = []
        for cf in coverage_files:
            cf_bytes = cf.read()
            cf_name = cf.name.lower()
            if cf_name.endswith(".pdf"):
                t = extract_pdf_text(cf_bytes)
                if t.strip():
                    cov_texts.append(t)
                else:
                    parts.append(make_inline_part(cf_bytes, "application/pdf"))
            else:
                mime = "image/png" if cf_name.endswith(".png") else "image/jpeg"
                parts.append(make_inline_part(cf_bytes, mime))
        if cov_texts:
            coverage_text = "\n\n".join(cov_texts)

        # Fee schedule
        if fee_file:
            fee_text = fee_schedule_to_text(fee_file)
            if fee_text is None:  # PDF
                fee_file.seek(0)
                raw_fee = fee_file.read()
                t = extract_pdf_text(raw_fee)
                if t.strip():
                    fee_text = t
                else:
                    parts.append(make_inline_part(raw_fee, "application/pdf"))

        try:
            result = run_check(api_key, model_choice, parts, benefits_text, coverage_text, fee_text)
        except json.JSONDecodeError as e:
            st.error(f"Gemini returned unexpected output: {e}")
            st.stop()
        except Exception as e:
            st.error(f"API error: {e}")
            st.stop()

    # ── results ───────────────────────────────────────────────────────────────

    overall = result.get("overall", "FLAG")
    st.markdown(f"## Overall Result: {render_status(overall)}")
    if result.get("action_recommendation"):
        st.info(f"**Action:** {result['action_recommendation']}")

    st.divider()
    r1, r2, r3 = st.columns(3)

    with r1:
        c1 = result.get("checkpoint_1", {})
        st.markdown(f"### CP1 — Coverage vs Benefits\n{render_status(c1.get('status', 'FLAG'))}")
        st.caption(c1.get("summary", ""))
        findings = c1.get("findings", [])
        if findings:
            st.dataframe(
                pd.DataFrame([{
                    "Code": f.get("procedure_code", ""),
                    "Benefits": f.get("benefits_value", ""),
                    "Coverage": f.get("coverage_value", ""),
                    "Gap": f.get("discrepancy", ""),
                    "Note": f.get("note", ""),
                } for f in findings]),
                use_container_width=True, hide_index=True,
            )

    with r2:
        c2 = result.get("checkpoint_2", {})
        st.markdown(f"### CP2 — Insurance Name\n{render_status(c2.get('status', 'FLAG'))}")
        st.caption(c2.get("summary", ""))
        st.markdown(f"- **Benefits:** {c2.get('benefits_insurance', 'N/A')}")
        st.markdown(f"- **Coverage:** {c2.get('coverage_insurance', 'N/A')}")
        st.markdown(f"- **Fee Schedule:** {c2.get('fee_schedule_insurance', 'N/A')}")

    with r3:
        c3 = result.get("checkpoint_3", {})
        st.markdown(f"### CP3 — UCR / Fee Alignment\n{render_status(c3.get('status', 'FLAG'))}")
        st.caption(c3.get("summary", ""))
        findings3 = c3.get("findings", [])
        if findings3:
            st.dataframe(
                pd.DataFrame([{
                    "Code": f.get("procedure_code", ""),
                    "Coverage Fee": f.get("coverage_fee", ""),
                    "Fee Schedule": f.get("fee_schedule_fee", ""),
                    "Gap": f.get("discrepancy", ""),
                    "Note": f.get("note", ""),
                } for f in findings3]),
                use_container_width=True, hide_index=True,
            )

    with st.expander("Raw JSON output"):
        st.json(result)
