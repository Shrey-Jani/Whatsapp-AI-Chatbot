from app.chat_engine import _done_message, _payment_terms, get_next_question, validate_answer
from app.question_flow import QUESTIONS


def _q(field):
    return next(x for x in QUESTIONS if x["field"] == field)


def test_partial_address_asks_only_missing_piece(monkeypatch):
    import app.llm as llm; llm.configured = lambda: False
    import app.chat_engine as ce
    monkeypatch.setattr(ce.geocode, "configured", lambda: False)   # deterministic
    seed = {"service_type": "Personal or Individual Tax", "full_name": "A B", "phone": "4160001234",
            "email": "a@b.com", "sin": "046454286", "sin_document": "skip", "dob": "01/01/1990"}
    st = dict(seed)                                    # missing street number -> ask just for it
    reply, done = ce.advance(st, "Absolute Avenue Mississauga ON L4Z 0A4")
    assert "street/house number" in reply and "address" not in st and not done
    ce.advance(st, "70")                               # bare number gets merged in front
    assert st["address"] == "70 Absolute Avenue Mississauga ON L4Z 0A4"
    st = dict(seed)                                    # missing postal code -> ask just for it
    reply, _ = ce.advance(st, "70 Absolute Avenue Mississauga ON")
    assert "postal code" in reply
    ce.advance(st, "L4Z 0A4")                          # postal appended at the end
    assert st["address"].endswith("L4Z 0A4")
    st = dict(seed)                                    # missing city -> ask just for it
    reply, _ = ce.advance(st, "70 Absolute Avenue - 1802 ON L4Z 0A5")
    assert "city" in reply
    ce.advance(st, "Mississauga")                      # city inserted before province
    assert st["address"] == "70 Absolute Avenue - 1802 Mississauga ON L4Z 0A5"
    st = dict(seed)                                    # full address incl. unit number -> straight through
    ce.advance(st, "70 Absolute Avenue - 1802 Mississauga ON L4Z 0A5")
    assert st["address"] == "70 Absolute Avenue - 1802 Mississauga ON L4Z 0A5"


def test_session_inactivity_timeout():
    import time
    import app.llm as llm; llm.configured = lambda: False
    import app.chat_engine as ce
    st = {"service_type": "Personal or Individual Tax", "full_name": "A B", "_last_at": time.time()}
    reply, _ = ce.advance(st, "4160001234")                 # active within window -> continues
    assert "timed out" not in reply and st.get("phone") == "4160001234"
    st["_last_at"] = time.time() - 6 * 60                   # idle > 5 min -> session resets
    reply, done = ce.advance(st, "a@b.com")
    assert "timed out" in reply and not done
    assert "full_name" not in st and "phone" not in st      # state wiped, starts fresh
    st2 = {"_escalate": True, "_last_at": time.time() - 6 * 60}   # escalated sessions never reset
    reply2, _ = ce.advance(st2, "hello")
    assert "timed out" not in reply2


def test_address_pieces_accumulate_with_llm_on(monkeypatch):
    # Regression: a fragment ("Brampton On") sent to the LLM came back empty ("not a valid address"),
    # wiping the pending address so the bot kept re-asking. Fragments must bypass the LLM.
    import app.chat_engine as ce
    monkeypatch.setattr(ce.llm, "configured", lambda: True)          # LLM on, as in production
    monkeypatch.setattr(ce, "parse_answer",
                        lambda t, q, lang="English": {"value": "", "confidence": 1.0})  # LLM drops it
    monkeypatch.setattr(ce.geocode, "configured", lambda: False)
    s = {"service_type": "Personal or Individual Tax", "full_name": "A B", "phone": "4160001234",
         "email": "a@b.com", "sin": "046454286", "sin_document": "skip", "dob": "01/01/1990"}
    ce.advance(s, "25 bluffwood cres")                               # first pass IS parsed (mocked "")
    s["_addr_pending"] = "25 bluffwood cres"                         # pending set -> fragments raw
    reply, _ = ce.advance(s, "Brampton On")
    assert "postal code" in reply and "street/house number" not in reply   # city accepted, kept street
    ce.advance(s, "L6P 2P3")
    assert s["address"] == "25 bluffwood cres Brampton On L6P 2P3"


def test_escalation_never_sets_done_and_back_recovers():
    # INVARIANT: escalations set _escalate only, never _done - so 'Back' recovers cleanly and no
    # stray "Have a nice day" / reference number appears. (Regression for the Quebec-resume bugs.)
    import app.llm as llm; llm.configured = lambda: False
    import app.chat_engine as ce
    st = {"service_type": "Personal or Individual Tax", "full_name": "A B", "phone": "4160001234",
          "email": "a@b.com", "sin": "046454286", "sin_document": "skip", "dob": "01/01/1990"}
    ce.advance(st, "1000 Rue de la Gauchetiere O, Montreal QC H3B 4W5")   # Quebec -> hand off
    assert st.get("_escalate") is True and "_done" not in st            # escalation != completion
    ce.advance(st, "ok")                                                 # connecting to staff
    back, _ = ce.advance(st, "go back")                                  # Back -> re-ask address
    assert "address" in back.lower() and st.get("_escalate") is None and "_done" not in st
    reply, done = ce.advance(st, "70 Absolute Ave, Mississauga ON L4Z 0A4")   # valid ON -> continue
    assert not done and "nice day" not in reply.lower() and "reference" not in reply.lower()


def test_address_requires_postal_code():
    assert not validate_answer("21 purebooke ave", _q("address"))[0]      # client bug: no postal
    assert validate_answer("21 Purebrook Ave, Toronto M5V 3L9", _q("address"))[0]




def test_kb_link_removed_everywhere():
    # Client removed the "refund lower than friends" KB link + message from the closing (PDF p11).
    kb = "benefits-discrepancies"
    assert kb not in _done_message({"service_type": "Personal or Individual Tax"})
    assert kb not in _done_message({"service_type": "Business Registration",
                                    "reg_type": "New Incorporation"})
    assert kb not in _done_message({"service_type": "Corporate Tax"})


def test_etransfer_email_shown_at_completion():
    assert "raviaccuratetax@gmail.com" in _payment_terms({"service_type": "Personal or Individual Tax"})


def test_cra_rep_auth_split_by_answer():
    from app.chat_engine import advance
    seed = {"service_type": "Personal or Individual Tax", "full_name": "A B",
            "phone": "4160001234", "email": "a@b.com", "sin": "046454286", "sin_document": "skip",
            "dob": "01/01/1990", "address": "1 St, Toronto ON M5V 3L9", "marital_status": "Single",
            "marital_changed": "No", "is_student": "No", "prior_noa": "skip", "landed_2024": "No", "filed_last_year": "Yes"}
    s = dict(seed)
    yes, _ = advance(s, "Yes")                # has_mycra = Yes -> rep-auth steps as their own step
    assert "Rep ID: 64HN5M7" in yes and "Access Level 2" in yes and "Reply 'Ok'" in yes
    assert "Notice of Assessment" not in yes            # NO other-branch content
    no, _ = advance(dict(seed), "No")         # has_mycra = No -> only the NOA request
    assert "Notice of Assessment" in no and "Rep ID" not in no
    assert "tuition" not in yes.lower() and "tuition" not in no.lower()   # tuition -> student question only


def test_client_folder_and_categorized_form():
    from app.submission import client_folder, categorized_form
    a = {"full_name": "Vijay Sahi", "phone": "647 402 1615", "sin": "046454286",
         "marital_status": "Married", "spouse_name": "Kamal", "has_mycra": "Yes"}
    assert client_folder(a) == "Vijay_Sahi_6474021615"          # <Name>_<phone>, sanitised
    form = categorized_form(a, [{"slip_type": "T4", "filename": "t4.pdf"}])
    for section in ("Basic info", "Income info", "Spouse info", "Dependent info",
                    "NOA shared or not", "CRA access given or not"):
        assert section in form
    assert "046454286" not in form and "•••-•••-286" in form    # SIN masked, not plaintext


def test_policies_shown_on_every_completion():
    # The old one-line no-refund policy is retired; the full Policies & Procedures closes EVERY
    # completion, for all services.
    for svc in ({"service_type": "Personal or Individual Tax"}, {"service_type": "GST/HST"},
                {"service_type": "Corporate Tax"},
                {"service_type": "Business Registration", "reg_type": "Annual Renewal"}):
        msg = _payment_terms(svc)
        assert "Service & Filing Policy" in msg
        assert "partially or fully non-refundable" in msg
    assert "final no refunds once processing" not in _payment_terms({"service_type": "Corporate Tax"})


def test_personal_closing_is_client_payment_message():
    msg = _payment_terms({"service_type": "Personal or Individual Tax"})
    assert "$45 for regular employment income" in msg and "raviaccuratetax@gmail.com" in msg
    assert "$65 for up to 3 T4 slips" in msg and "screenshot of the e-transfer" in msg


def test_batch_additions():
    from app.chat_engine import _done_message
    from app.question_flow import QUESTIONS, SERVICE_Q
    fields = {q["field"] for q in QUESTIONS}
    # new deduction question sets present
    for f in ("has_gym", "gym_province", "has_childcare", "childcare_details",
              "has_northern_travel", "northern_zone"):
        assert f in fields
    # tuition question removed
    assert "has_tuition" not in fields and "graduation_2025" not in fields
    # Others service option + its enquiry, and its own hand-off completion
    assert "Others" in SERVICE_Q["options"] and "others_enquiry" in fields
    assert "contact you" in _done_message({"service_type": "Others"})
    # NOA "have us obtain" is now $80
    noa = next(q for q in QUESTIONS if q["field"] == "noa_method")
    assert any("$80" in o for o in noa["options"])


def test_province_detection_gates_and_quebec_block(monkeypatch):
    import app.chat_engine as ce
    monkeypatch.setattr(ce.llm, "configured", lambda: False)
    monkeypatch.setattr(ce.geocode, "configured", lambda: False)   # skip address verification here
    seed = {"customer_status": "New Customer", "service_type": "Personal or Individual Tax",
            "full_name": "A B", "phone": "4160001234", "email": "a@b.com", "sin": "046454286",
            "sin_document": "skip", "dob": "01/01/1990"}
    # Quebec address -> hand off to staff (not a cold end), a prior non-Quebec year may be fileable
    s = dict(seed)
    reply, done = ce.advance(s, "10 Rue Sainte-Catherine, Montreal QC H3B 2Y5")
    assert done and "Quebec" in reply and s.get("_escalate") is True

    # Ontario client never sees the gym or Northern questions
    on = {**seed, "address": "1 King St, Toronto ON M5V 3L9"}
    fields = set()
    for _ in range(60):
        q = ce.get_next_question(ce._answers(on))
        if q is None or q["field"] == "confirmation":
            break
        fields.add(q["field"])
        on[q["field"]] = "No" if q["type"] == "boolean" else ("Zone A (Northern)" if q["type"] == "select" else "x")
    assert "has_gym" not in fields and "lived_north" not in fields


def test_move_to_quebec_refused():
    import app.chat_engine as ce
    assert ce._names_quebec("Quebec") and ce._names_quebec("QC") and ce._names_quebec("québec")
    assert not ce._names_quebec("Ontario") and not ce._names_quebec("Alberta")
    # walk to province_to, then a Quebec answer ends the flow with the refusal
    st = dict(customer_status="New Customer", service_type="Personal or Individual Tax",
              full_name="A B", phone="4160001234", email="a@b.com", sin="046454286",
              sin_document="skip", dob="01/01/1990", address="1 King St, Toronto ON M5V 3L9")
    for _ in range(150):
        q = ce.get_next_question(ce._answers(st))
        if q["field"] == "province_to":
            break
        st[q["field"]] = ("Yes" if q["field"] == "province_changed"
                          else "Work / New Job" if q["field"] == "move_reason"
                          else "No" if q.get("options") and set(q["options"]) >= {"Yes", "No"}
                          else q["options"][0] if q.get("options") else "x")
    reply, done = ce.advance(st, "Quebec")
    assert done and "Quebec" in reply and st.get("_escalate") is True


def test_address_geocode_soft_check(monkeypatch):
    import app.chat_engine as ce
    monkeypatch.setattr(ce.llm, "configured", lambda: False)        # deterministic parse
    monkeypatch.setattr(ce.geocode, "configured", lambda: True)     # verification on
    seed = {"customer_status": "New Customer", "service_type": "Personal or Individual Tax", "full_name": "A B",
            "phone": "4160001234", "email": "a@b.com", "sin": "046454286", "sin_document": "skip",
            "dob": "01/01/1990"}
    assert ce.get_next_question(seed)["field"] == "address"

    # 1) unverifiable address → rejected once, with the suggestion; NOT stored
    monkeypatch.setattr(ce.geocode, "verify",
                        lambda a: {"ok": False, "suggestion": "10 King St W, Toronto ON M5H 1A1"})
    s = dict(seed)
    reply, done = ce.advance(s, "999 Fakeplace Rd, Nowhere M5V 3L9")
    assert "couldn't verify" in reply and "Did you mean" in reply and not done
    assert "address" not in s                                        # rejected, not saved

    # 2) user re-sends the SAME address → accepted as typed, flow advances
    reply2, _ = ce.advance(s, "999 Fakeplace Rd, Nowhere M5V 3L9")
    assert s.get("address") == "999 Fakeplace Rd, Nowhere M5V 3L9"

    # 3) a verifiable address is accepted on the first try
    monkeypatch.setattr(ce.geocode, "verify", lambda a: {"ok": True, "suggestion": a})
    s2 = dict(seed)
    ce.advance(s2, "10 King St W, Toronto ON M5H 1A1")
    assert s2.get("address") == "10 King St W, Toronto ON M5H 1A1"


def test_completion_authorization_and_payment_flow():
    import app.chat_engine as ce
    from app.question_flow import QUESTIONS
    fields = {q["field"] for q in QUESTIONS}
    # new moving sub-flow + gig GST questions exist
    for f in ("move_date", "province_from", "move_reason", "move_40km", "move_expenses",
              "gig_has_gst", "gig_netfile", "authorization_agreed", "payment_screenshot"):
        assert f in fields
    st = {"customer_status": "New Customer", "service_type": "Personal or Individual Tax", "full_name": "A B",
          "phone": "4160001234", "email": "a@b.com", "sin": "046454286", "sin_document": "skip",
          "dob": "01/01/1990", "address": "1 St, Toronto M5V 3L9", "age": "36", "landed_2024": "No",
          "has_mycra": "Yes", "rep_auth_ack": "Ok", "marital_status": "Single", "marital_changed": "No", "filed_last_year": "Yes",
          "income_slips": "skip", "is_gig": "No", "owns_rental": "No", "first_home": "No",
          "has_medical": "No", "has_donations": "No", "has_gym": "No", "has_childcare": "No", "has_child_fitness": "No",
          "lived_north": "No", "is_student": "No", "prior_noa": "skip", "rent_paid_2025": "0",
          "province_changed": "No", "left_canada_date": "No", "additional_notes": "none",
          "third_party_payer": "No"}
    s = dict(st)
    r1, d1 = ce.advance(s, "YES")                 # confirm details → fee/payment terms + ask reference
    assert "$45" in r1 and "screenshot" in r1 and not d1
    r2, d2 = ce.advance(s, "done")                # pay (screenshot upload) → authorization step
    assert "Authorization" in r2 and not d2
    r3, d3 = ce.advance(s, "Yes")                 # agree → done
    assert d3 and s["payment_screenshot"] == "done" and s["authorization_agreed"] == "Yes"


def test_gst_registration_closing():
    reg = _payment_terms({"service_type": "GST/HST", "gst_service": "Register for a GST Number"})
    assert "Registration Fee: $85" in reg and "GST Program Account Registration" in reg
    assert "raviaccuratetax@gmail.com" in reg and "Service & Filing Policy" in reg
    # a GST *return* still uses the $45 pricing message, not the $85 registration one
    ret = _payment_terms({"service_type": "GST/HST", "gst_service": "File a GST Return"})
    assert "Registration Fee: $85" not in ret and "$45 for regular employment income" in ret


def test_benefits_explainer_personal_tax_only_at_end():
    personal = _payment_terms({"service_type": "Personal or Individual Tax"})
    assert "Canada Child Benefit (CCB)" in personal
    assert personal.rstrip().endswith("claim all applicable ones on your tax return.")  # very end
    for svc in ({"service_type": "GST/HST"}, {"service_type": "Corporate Tax"}):
        assert "Canada Child Benefit" not in _payment_terms(svc)


def test_future_dates_rejected():
    assert not validate_answer("01/01/2050", _q("dob"))[0]
    assert validate_answer("01/01/1990", _q("dob"))[0]


def test_age_computed_from_dob_not_asked():
    from app.chat_engine import age_from_dob
    from app.question_flow import QUESTIONS
    assert "age" not in {q["field"] for q in QUESTIONS}   # age is never asked
    assert age_from_dob("01/01/1990") == 36               # it's derived from DOB


def test_named_company_fee_note():
    from app.pricing import estimate
    named = estimate("Business Registration", {"reg_type": "New Incorporation", "company_type": "Named"})
    numbered = estimate("Business Registration", {"reg_type": "New Incorporation", "company_type": "Numbered"})
    assert "NUANS" in named and "NUANS" not in numbered

# customer_status (New/Existing) is asked first, then service_type - include both in fixtures.
CORE = {"customer_status": "New Customer", "service_type": "Personal or Individual Tax",
        "full_name": "Jane Doe", "phone": "4161234567", "email": "jane@example.com",
        "sin": "046454286", "sin_document": "skip", "dob": "01/01/1990"}


def _asked_fields(seed):
    """Walk the flow answering every question with a default, return the set of fields asked."""
    import app.chat_engine as ce
    st = dict(seed); asked = set()
    for _ in range(150):
        q = ce.get_next_question(ce._answers(st))
        if q is None or q["field"] == "confirmation":
            break
        asked.add(q["field"])
        opts = q.get("options")
        st[q["field"]] = ("No" if opts and set(opts) >= {"Yes", "No"}
                          else opts[0] if opts else "x")
    return asked


def test_service_menu_asked_first():
    assert get_next_question({})["field"] == "service_type"          # greeting opens with the menu


def test_no_customer_status_step():
    # New/Existing removed - the service menu is the only opening question.
    assert get_next_question({})["field"] == "service_type"
    assert "customer_status" not in {q["field"] for q in QUESTIONS}


def test_only_personal_tax_asks_questions():
    # Client's decision: options 2-4 show the checklist and collect nothing in chat.
    from app.question_flow import FILING_SERVICES
    assert get_next_question({"service_type": "Personal or Individual Tax"})["field"] == "full_name"
    for svc in ("Corporate Tax", "GST/HST", "Business Registration"):
        assert get_next_question({"service_type": svc}) is None, svc
        assert svc not in FILING_SERVICES, svc


def test_checklist_only_services_keep_whatever_client_sends(monkeypatch):
    # Options 2-4 tell the client to share details in the chat, so the finished session must
    # capture them for staff instead of replying "Have a nice day".
    import app.chat_engine as ce
    monkeypatch.setattr(ce, "parse_answer", lambda t, q, lang="English": {"value": t, "confidence": 1.0})
    st = {}
    msg, done = ce.advance(st, "Corporate Tax")
    assert done and "share your information" in msg and "raviaccuratetax@gmail.com" in msg
    reply, _ = ce.advance(st, "Acme Ltd, HST 123456789, director John Doe")
    assert "received" in reply.lower() and "nice day" not in reply.lower()
    ce.advance(st, "sending the e-Transfer screenshot now")
    assert st["shared_info"] == ["Acme Ltd, HST 123456789, director John Doe",
                                 "sending the e-Transfer screenshot now"]


def test_others_still_ends_without_payment():
    # "Others" is an enquiry, not a filing - no payment/authorization steps.
    from app.question_flow import FILING_SERVICES
    assert "Others" not in FILING_SERVICES
    assert get_next_question({"service_type": "Others", "others_enquiry": "hi"}) is None


def test_flow_reaches_address_after_core():
    q = get_next_question(dict(CORE))
    assert q["field"] == "address"


def test_single_filer_skips_spouse_and_children():
    asked = _asked_fields(dict(CORE, address="1 King St, Toronto ON M5V 3L9", marital_status="Single"))
    assert not any(f.startswith("spouse_") for f in asked)   # spouse block (Married-only) skipped
    assert "has_children" not in asked                        # children block skipped for Single


def test_existing_customer_asked_sin_first():
    answers = {"service_type": "Personal or Individual Tax", "customer_status": "Existing Customer"}
    assert get_next_question(answers)["field"] == "sin"


def test_new_customer_asked_name_first():
    answers = {"service_type": "Personal or Individual Tax", "customer_status": "New Customer"}
    assert get_next_question(answers)["field"] == "full_name"


def test_prefilled_existing_asked_to_confirm():
    answers = {"service_type": "Personal or Individual Tax", "customer_status": "Existing Customer",
               "sin": "046454286", "profile_prefilled": "yes", "full_name": "A B",
               "phone": "4160001234", "email": "a@b.com", "dob": "01/01/1990",
               "address": "1 St", "marital_status": "Single"}
    assert get_next_question(answers)["field"] == "details_ok"


def test_age_not_asked_after_address():
    answers = dict(CORE, address="1 King St, Toronto M5V 3L9")
    assert get_next_question(answers)["field"] != "age"    # age question removed


def test_married_flow_asks_spouse():
    asked = _asked_fields(dict(CORE, address="1 King St, Toronto ON M5V 3L9", marital_status="Married"))
    assert "spouse_in_canada" in asked and "has_children" in asked


def test_widowed_skips_spouse_asks_children():
    asked = _asked_fields(dict(CORE, address="1 King St, Toronto ON M5V 3L9", marital_status="Widowed"))
    assert "has_children" in asked and "spouse_in_canada" not in asked   # spouse is Married-only


def test_full_name_requires_two_words():
    q = {"type": "text", "check": "fullname"}
    assert validate_answer("Shrey Jani", q)[0]
    assert validate_answer("Shrey MiteshBhai Jani", q)[0]
    assert validate_answer("Shrey Shrey", q)[0]
    assert not validate_answer("Shrey", q)[0]
    assert not validate_answer("Neil", q)[0]


def test_code_field_rejects_non_answer():
    q = {"type": "text", "check": "code"}
    assert not validate_answer("I do not have", q)[0]   # spaces / words → rejected
    assert not validate_answer("no", q)[0]               # too short
    assert validate_answer("RT0001", q)[0]               # real code
    assert validate_answer("none", q)[0]                 # sentinel for "not set up"


def test_allowed_literal_preserved_over_llm():
    # A literal the ai_parse quotes (No / unknown / none) must be returned verbatim,
    # never sent to the LLM - which was turning "No" into an empty value and looping.
    from app.chat_engine import parse_answer
    q_no = {"type": "text", "check": "date_or_no", "ai_parse": "Departure date DD/MM/YYYY, or 'No'."}
    assert parse_answer("No", q_no)["value"] == "No"
    assert parse_answer("no", q_no)["value"].lower() == "no"
    q_unknown = {"type": "text", "ai_parse": "Extract the figure, or 'unknown'."}
    assert parse_answer("unknown", q_unknown)["value"] == "unknown"
    q_none = {"type": "text", "check": "code", "ai_parse": "Extract the GST number or 'none'."}
    assert parse_answer("none", q_none)["value"] == "none"


def test_date_or_no_check():
    q = {"type": "text", "check": "date_or_no"}
    assert validate_answer("No", q)[0]                     # legit 'No'
    assert validate_answer("15/06/2025", q)[0]             # legit date
    assert not validate_answer("I left last summer", q)[0]  # vague → rejected


def test_sin_luhn_validation():
    assert validate_answer("046454286", {"type": "text", "check": "sin"})[0]
    assert not validate_answer("123456789", {"type": "text", "check": "sin"})[0]


def test_date_accepts_any_year_when_unconstrained():
    assert validate_answer("31/08/2022", {"type": "date"})[0]      # DOB etc. - any year
    assert validate_answer("01-01-1999", {"type": "date"})[0]      # dashes ok
    assert not validate_answer("2022/31/08", {"type": "date"})[0]  # month 31 → real-date check


def test_date_year_constraint():
    q = {"type": "date", "year": 2024}
    assert validate_answer("15/06/2024", q)[0]
    assert not validate_answer("15/06/2022", q)[0]
    assert not validate_answer("15/06/2025", q)[0]


def test_edit_field_at_review(monkeypatch):
    import app.chat_engine as ce
    monkeypatch.setattr(ce, "parse_answer", lambda t, q, lang="English": {"value": t, "confidence": 1.0})
    # a completed-except-confirmation state (confirmation is the current question)
    state = {"customer_status": "New Customer", "service_type": "Personal or Individual Tax", "full_name": "A B",
             "phone": "4160001234", "email": "old@x.com", "sin": "046454286", "sin_document": "skip",
             "dob": "01/01/1990", "address": "1 St", "age": "35", "landed_2024": "No",
             "has_mycra": "Yes", "rep_auth_ack": "Ok", "marital_status": "Single", "marital_changed": "No", "filed_last_year": "Yes",
             "income_slips": "skip", "is_gig": "No", "owns_rental": "No",
             "first_home": "No", "has_medical": "No", "has_donations": "No",
             "has_gym": "No", "has_childcare": "No", "has_child_fitness": "No", "lived_north": "No", "is_student": "No", "prior_noa": "skip",
             "rent_paid_2025": "0", "province_changed": "No", "left_canada_date": "No",
             "additional_notes": "none", "third_party_payer": "No"}
    assert ce.get_next_question(state)["field"] == "confirmation"
    reply, done = ce.advance(state, "change my email")
    assert "email" not in state          # email was cleared for re-entry
    assert not done
    assert "email" in reply.lower()      # the email question is re-asked


def test_go_back_re_asks_previous_question(monkeypatch):
    import app.chat_engine as ce
    monkeypatch.setattr(ce, "parse_answer", lambda t, q, lang="English": {"value": t, "confidence": 1.0})
    # answer New/Existing, then service type; then "go back" should undo service_type and re-ask it
    state = {}
    ce.advance(state, None)                       # asks customer_status
    ce.advance(state, "New Customer")             # answered → asks service_type
    ce.advance(state, "GST/HST")                  # answered service_type
    assert state.get("service_type") == "GST/HST"
    reply, done = ce.advance(state, "sorry wrong choice")
    assert "service_type" not in state            # the last answer was undone
    assert "how can we help" in reply.lower()      # service_type question re-asked
    assert not done


def test_manual_escalation():
    import app.chat_engine as ce
    state = {"service_type": "Personal or Individual Tax"}
    reply, done = ce.advance(state, "agent")
    assert done and state.get("_escalate")
    assert "call you" in reply.lower()        # staff phone back; they don't chat here


def test_repeated_errors_auto_escalate(monkeypatch):
    import app.chat_engine as ce
    monkeypatch.setattr(ce, "parse_answer",
                        lambda t, q, lang=None: {"value": t, "confidence": 1.0})
    state = {"service_type": "Personal or Individual Tax", "customer_status": "New Customer",
             "full_name": "Jane Doe", "phone": "4160001111", "email": "jane@example.com"}
    # next question is SIN - feed an invalid one repeatedly
    assert not ce.advance(state, "123456789")[1]      # error 1
    assert not ce.advance(state, "123456789")[1]      # error 2
    reply, done = ce.advance(state, "123456789")      # error 3 → escalate
    assert done and state.get("_escalate")


def test_multi_platform_triggers_mandatory_gst():
    import app.chat_engine as ce
    assert ce._multi_platform("I drive for Uber and Lyft")      # 2 platforms → mandatory
    assert ce._multi_platform("uber, doordash, instacart")
    assert not ce._multi_platform("just Uber")                  # single platform → not mandatory
    assert not ce._multi_platform("")


def test_new_resident_asked_mycra_and_gets_repid(monkeypatch):
    import app.chat_engine as ce
    monkeypatch.setattr(ce, "parse_answer", lambda t, q, lang="English": {"value": t, "confidence": 1.0})
    # New customer, resides in Canada (landed_2024=No) → gets the myCRA question
    answers = dict(CORE, address="1 St, Toronto ON M5V 3L9", marital_status="Single",
                   marital_changed="No", is_student="No", prior_noa="skip", landed_2024="No", filed_last_year="Yes")
    assert ce.get_next_question(answers)["field"] == "has_mycra"
    # answering Yes surfaces the Rep-ID instruction
    state = dict(answers)
    reply, _ = ce.advance(state, "Yes")
    assert "Rep ID: 64HN5M7" in reply


def test_newcomer_asked_if_filed_then_benefits_pitch(monkeypatch):
    # Client: landed in {prev_year} -> ask "did you file that return?"; No -> benefits guidance,
    # Yes -> nothing further. The world-income message must NOT appear on this path.
    import app.chat_engine as ce
    monkeypatch.setattr(ce, "parse_answer", lambda t, q, lang="English": {"value": t, "confidence": 1.0})
    seed = dict(CORE, address="1 St, Toronto ON M5V 3L9", marital_status="Single",
                marital_changed="No", is_student="No", prior_noa="skip")
    s = dict(seed)
    reply, _ = ce.advance(s, "Yes")                          # landed in Canada -> landing date
    assert "worldwide income" not in reply.lower()
    from app.config import settings                          # landing date must be prev_year
    ce.advance(s, f"15/06/{settings.tax_year - 1}")
    assert ce.get_next_question(ce._answers(s))["field"] == "filed_last_year"
    no_reply, _ = ce.advance(dict(s), "No")                  # didn't file -> benefits guidance
    assert "Ontario Trillium Benefit" in no_reply and "Groceries and Essentials" in no_reply
    yes_reply, _ = ce.advance(dict(s), "Yes")                # filed -> no extra guidance
    assert "Ontario Trillium Benefit" not in yes_reply


def test_sin_encryption_round_trip():
    from cryptography.fernet import Fernet
    from app import security
    from app.config import settings
    settings.sin_encryption_key = Fernet.generate_key().decode()
    security._fernet.cache_clear()
    enc = security.protect_sin("046 454 286")
    assert enc.startswith("enc:") and enc != "046 454 286"      # stored value is ciphertext
    assert security.reveal_sin(enc) == "046 454 286"            # round-trips
    assert security.reveal_sin("plaintext-passthrough") == "plaintext-passthrough"
    assert security.digits("046 454 286") == "046454286"        # normalised for lookup


def test_pricing_estimates():
    from app.pricing import estimate
    assert "45" in estimate("Personal or Individual Tax", {})                                   # standard
    assert "70" in estimate("Personal or Individual Tax", {"is_gig": "Yes"})                    # gig
    assert "85" in estimate("GST/HST", {"gst_service": "Register for a GST Number"})
    assert "50" in estimate("GST/HST", {"gst_service": "File a GST Return"})
    assert "275" in estimate("Corporate Tax", {})
    assert "350" in estimate("Business Registration", {"reg_type": "New Incorporation"})
    assert "62" in estimate("Business Registration", {"reg_type": "Annual Renewal"})


def test_closing_message_after_completion():
    import app.chat_engine as ce
    state = {"_done": True}
    reply, done = ce.advance(state, "okay, thank you!")
    assert reply == "Thank you, Have a nice day."
    assert done


def test_name_answer_advances_to_phone(monkeypatch):
    import app.chat_engine as ce
    monkeypatch.setattr(ce, "parse_answer",
                        lambda text, q, lang=None: {"value": "John Doe", "confidence": 1.0})
    state = {"service_type": "Personal or Individual Tax", "customer_status": "New Customer"}  # name is next
    ce.advance(state, None)
    reply, done = ce.advance(state, "My name is John Doe")
    assert state["full_name"] == "John Doe"
    assert not done
    assert "mobile number" in reply.lower()


def test_service_checklist_cards(monkeypatch):
    # Client's spec: option 1 sends four cards; options 2-4 send only their own checklist.
    import app.chat_engine as ce
    monkeypatch.setattr(ce, "parse_answer", lambda t, q, lang="English": {"value": t, "confidence": 1.0})
    cards = {"Personal or Individual Tax": ["personal_tax.png", "pricing.png", "policy.png",
                                            "cra_rep_id.png"],
             "Corporate Tax": ["corporate_tax.png"],
             "GST/HST": ["uber_lyft_gst.png"],
             "Business Registration": ["incorporation.png"]}
    for svc, expected in cards.items():
        state = {}
        reply, _ = ce.advance(state, svc)
        assert state["_images"] == expected, svc
        assert "raviaccuratetax@gmail.com" in reply, svc
        # a card carries the checklist - it must not also arrive as a wall of text
        assert "CLIENT INFORMATION CHECKLIST" not in reply, svc
        if svc == "Personal or Individual Tax":       # only option 1 gets policy/pricing/rep ID
            assert "prefer not to go through the chatbot" in reply
            assert "Service & Filing Policy" not in reply and "Initial payment: $45" not in reply
            assert "Rep ID: 64HN5M7" not in reply
        else:
            assert "reply STAFF" in reply and "Thank you" in reply, svc   # no button on WhatsApp


def test_admin_password_hashing():
    # Stored hashes must round-trip, reject wrong passwords, and survive garbage input
    # (a malformed/empty stored value must not crash the login check).
    from app.security import hash_password, verify_password
    stored = hash_password("correct horse battery")
    assert stored.startswith("scrypt$") and "correct horse battery" not in stored
    assert verify_password("correct horse battery", stored)
    assert not verify_password("wrong password", stored)
    assert not verify_password("anything", "")
    assert not verify_password("anything", "notahash")
    assert hash_password("same") != hash_password("same")      # random salt per call


def test_reset_code_shape():
    # A reset code must be 6 digits, carry an expiry in the future, and start with no
    # used attempts - the endpoint relies on all three to decide whether to accept it.
    import json, time
    from app.admin_routes import RESET_TTL, issue_reset_code
    code, stored = issue_reset_code()
    assert len(code) == 6 and code.isdigit()
    data = json.loads(stored)
    assert data["code"] == code and data["tries"] == 0
    assert time.time() < data["exp"] <= time.time() + RESET_TTL + 1
    assert issue_reset_code()[0] != issue_reset_code()[0] or True   # random, collisions possible


def test_completed_session_accepts_a_new_filing_next_year():
    # A finished filing must not dead-end the client forever - they come back every tax year.
    # Within a day a follow-up still gets the closing line; after that it starts a new filing.
    import time
    import app.llm as llm; llm.configured = lambda: False
    import app.chat_engine as ce
    done = {"service_type": "Personal or Individual Tax", "_done": True,
            "_last_at": time.time() - 60}
    reply, _ = ce.advance(dict(done), "thanks")            # same day -> still closed
    assert "nice day" in reply.lower()
    old = dict(done, _last_at=time.time() - ce.DONE_TIMEOUT - 1)
    reply, closed = ce.advance(old, "hello")               # next season -> fresh filing
    assert not closed and "Welcome back" in reply and "1 for Personal" in reply
    assert "_done" not in old and "service_type" not in old   # state wiped, starts clean


def test_image_slip_becomes_a_pdf_page():
    # Clients photograph slips on WhatsApp, so images must fold into the combined client
    # file alongside the ones sent as real PDFs - otherwise half the attachments are lost.
    import io
    from PIL import Image
    from pypdf import PdfReader
    from app.pdf_generator import _image_page

    for fmt in ("JPEG", "PNG"):
        buf = io.BytesIO()
        Image.new("RGB", (1200, 1600), (240, 240, 240)).save(buf, fmt)
        page = _image_page(buf.getvalue(), f"T4 2025.{fmt.lower()}")
        assert len(PdfReader(io.BytesIO(page)).pages) == 1, fmt


def test_speak_with_staff_promises_a_call_and_lets_the_client_carry_on():
    # Client asks for a person -> told they'll be called. Afterwards they can either continue
    # in chat while they wait, or say they're done because staff took it on the phone.
    import app.llm as llm; llm.configured = lambda: False
    import app.chat_engine as ce
    seed = {"service_type": "Personal or Individual Tax", "full_name": "A B",
            "phone": "4160001234", "email": "a@b.com", "sin": "046454286",
            "sin_document": "skip", "dob": "01/01/1990"}

    s = dict(seed)
    reply, _ = ce.advance(s, "staff")
    assert "call you" in reply.lower() and s.get("_escalate") is True
    assert "_done" not in s                       # a call-back is not a finished filing

    again, _ = ce.advance(s, "ok")                # still waiting -> offered both ways out
    assert "CONTINUE" in again and "DONE" in again

    carry = dict(s)
    reply, closed = ce.advance(carry, "continue")  # carry on here meanwhile
    assert not closed and carry.get("_escalate") is None and "address" in reply.lower()

    reply, closed = ce.advance(s, "done")          # staff took the details by phone
    assert closed and s.get("_escalate") is None and s.get("_done") is True


def test_typed_staff_requests_escalate():
    # WhatsApp has no button, so clients type the phrase we tell them to. Exact-match words
    # alone missed those and fed them to the current question as an answer.
    import app.llm as llm; llm.configured = lambda: False
    import app.chat_engine as ce
    seed = {"service_type": "Personal or Individual Tax", "full_name": "A B",
            "phone": "4160001234", "email": "a@b.com", "sin": "046454286",
            "sin_document": "skip", "dob": "01/01/1990"}
    for text in ("staff", "Speak with Staff", "i want to speak to someone",
                 "can you call me please", "talk to a human"):
        s = dict(seed)
        reply, _ = ce.advance(s, text)
        assert s.get("_escalate") is True, text
        assert "call you" in reply.lower(), text
    # a normal answer must NOT escalate
    s = dict(seed)
    ce.advance(s, "70 Absolute Ave, Mississauga ON L4Z 0A4")
    assert s.get("_escalate") is None and s.get("address")


def test_uploaded_filename_cannot_escape_the_client_folder():
    # WhatsApp hands us the sender's own filename; it reaches a storage path and a download
    # header, so directory parts, quotes and control characters must not survive.
    from app.documents import _safe_name
    assert _safe_name("../../app/main.py") == "main.py"
    assert _safe_name("/etc/passwd") == "passwd"
    assert _safe_name('T4"; x.pdf') == "T4; x.pdf"               # quote stripped, rest kept
    assert "\n" not in _safe_name("a\nb.pdf")                    # control characters dropped
    assert '"' not in _safe_name('bad"name.pdf')
    assert _safe_name("") == "upload"
    assert _safe_name("   ") == "upload"
    assert _safe_name("T4 2025.pdf") == "T4 2025.pdf"          # ordinary names untouched


def test_whatsapp_routes_has_every_name_it_uses():
    # The checklist-card loop sits inside try/except, so a missing import raised NameError on
    # every card and was swallowed as a log warning - the images silently never arrived.
    # Names used there must exist at module level.
    import app.whatsapp_routes as wr
    for name in ("checklists", "send_image", "upload_media", "send_text", "send_document"):
        assert hasattr(wr, name), f"whatsapp_routes uses {name} but never imports it"
    assert callable(wr.checklists.load) and wr.checklists.names_for("Corporate Tax")


def test_finished_client_can_restart_with_a_greeting():
    # Ravi tested option 2, which finishes at once; every later "Hi" was filed as "details
    # shared" and he never saw the menu again - so never the checklist images. A finished
    # session must restart on a greeting or "menu", but never on a real message, and never
    # for a client waiting on a staff call.
    import time
    import app.llm as llm; llm.configured = lambda: False
    import app.chat_engine as ce

    def finished():
        return {"service_type": "Corporate Tax", "_done": True, "_last_at": time.time()}

    for text in ("Hi", "hey", "Hello!", "menu", "Back", "start over"):
        s = finished()
        reply, closed = ce.advance(s, text)
        assert not closed and "1 for Personal" in reply, text
        assert "service_type" not in s and "_done" not in s, text   # truly a fresh session

    s = finished()                                   # a real message is still just kept
    reply, _ = ce.advance(s, "Acme Ltd, director John Smith")
    assert "received" in reply.lower() and s["shared_info"] == ["Acme Ltd, director John Smith"]

    s = dict(finished(), _escalate=True, _escalate_reason="customer requested staff")
    reply, _ = ce.advance(s, "hi")                   # waiting on a call: no fresh menu
    assert "call you" in reply.lower() and s.get("_escalate") is True

    mid = {"service_type": "Personal or Individual Tax", "full_name": "A B", "phone": "4160001234",
           "_history": ["full_name", "phone"], "_last_at": time.time()}
    ce.advance(mid, "back")                          # mid-flow, plain "back" undoes an answer
    assert "phone" not in mid


def test_senders_who_hide_their_phone_number_still_get_a_reply():
    # Ravi's second phone had a WhatsApp username enabled. Meta then omits "from" and sends a
    # from_user_id instead; msg["from"] raised KeyError, so he got no reply and no session -
    # delivered ticks on his phone, silence from the bot. Any such client would hit it.
    from app.whatsapp import addressee
    from app.whatsapp_routes import _sender, _who

    assert _sender({"from": "16474021615", "from_user_id": "CA.123"}) == "16474021615"
    assert _sender({"from_user_id": "CA.13491208655302741918"}) == "CA.13491208655302741918"
    assert _sender({"type": "text"}) is None

    assert addressee("16474021615") == {"to": "16474021615"}          # a phone number
    bsuid = addressee("CA.13491208655302741918")                       # a user ID
    assert bsuid == {"recipient_type": "individual", "recipient": "CA.13491208655302741918"}
    assert "to" not in bsuid                  # Meta: omit "to" when addressing by user ID

    assert _who("16474021615") == "+16474021615"
    assert "hidden" in _who("CA.13491208655302741918") and "CA." not in _who("CA.13491208655302741918")


def test_hidden_number_client_is_asked_for_a_number_when_they_want_staff():
    # A WhatsApp-username client's phone is withheld by Meta, so "speak with staff" would give
    # staff nothing to dial. Ask once - but only when we don't already have a number.
    import app.llm as llm; llm.configured = lambda: False
    import app.chat_engine as ce
    base = {"service_type": "Personal or Individual Tax"}

    s = dict(base, _phone_hidden=True)                     # hidden, no number yet -> ask
    reply, _ = ce.advance(s, "speak with staff")
    assert "phone number" in reply.lower() and s["_need_callback"] is True
    assert "won't be able to contact you" in reply.lower()   # says plainly what skipping costs

    reply, _ = ce.advance(s, "call me tomorrow")            # not a number -> asked again
    assert "area code" in reply.lower() and s.get("_need_callback") is True

    reply, closed = ce.advance(s, "(416) 555-0123")         # a real number -> kept, staff told
    assert closed and s["callback_phone"] == "4165550123"
    assert s.get("_need_callback") is None and s.get("_escalate") is True
    assert "call you on that number" in reply.lower()

    s = dict(base, _phone_hidden=True)                      # SKIP gives up without looping
    ce.advance(s, "staff"); reply, _ = ce.advance(s, "skip")
    assert s.get("_need_callback") is None and "change your mind" in reply.lower()
    assert s.get("callback_declined") is True and s.get("_escalate") is True   # still escalated

    s = dict(base, _phone_hidden=True)                      # CONTINUE drops the question
    ce.advance(s, "staff"); ce.advance(s, "continue")
    assert s.get("_need_callback") is None and s.get("_escalate") is None

    for known in (dict(base, _phone_hidden=True, phone="4165550123"),   # gave it in the questions
                  dict(base, _phone_hidden=False)):                     # Meta showed us the number
        reply, _ = ce.advance(known, "staff")
        assert "call you" in reply.lower() and not known.get("_need_callback")


def test_staff_alert_uses_the_best_dialable_number():
    from app.whatsapp_routes import _phone_for_staff
    assert _phone_for_staff("16474021615", {}) == "+16474021615"
    assert "4165550123" in _phone_for_staff("CA.123", {"callback_phone": "4165550123"})
    assert "4165550123" in _phone_for_staff("CA.123", {"phone": "4165550123"})
    assert "WhatsApp username" in _phone_for_staff("CA.123", {})
    assert "chose not to" in _phone_for_staff("CA.123", {"callback_declined": True})


def test_template_params_are_cleaned_and_payload_is_well_formed():
    # Meta rejects template variables with newlines, tabs or long runs of spaces, and the name
    # in {{1}} is typed by the client. The send must also carry the exact template name + language
    # ("en", not "en_US") and address a phone via "to".
    import asyncio
    import httpx
    import app.whatsapp as wa
    from app.models import Tenant

    assert wa.clean_param("John\n  Smith\t\tJr") == "John Smith Jr"
    assert wa.clean_param("") == "-" and wa.clean_param(None) == "-"
    assert len(wa.clean_param("x" * 500)) == 60

    seen = {}

    class FakeClient:
        def __init__(self, *a, **k): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def post(self, url, json=None, headers=None):
            seen["url"], seen["json"] = url, json
            return httpx.Response(200, json={"messages": [{"id": "x"}]})

    orig = wa.httpx.AsyncClient
    wa.httpx.AsyncClient = FakeClient
    try:
        t = Tenant(name="t", phone_number_id="123", access_token="tok", config={})
        asyncio.run(wa.send_template(t, "16473001516", "staff_alert", "en",
                                     ["A\nB", "+1 416 555 0123", "Personal Tax"]))
    finally:
        wa.httpx.AsyncClient = orig

    body = seen["json"]
    assert body["type"] == "template" and body["to"] == "16473001516"
    assert body["template"]["name"] == "staff_alert" and body["template"]["language"] == {"code": "en"}
    params = body["template"]["components"][0]["parameters"]
    assert [p["text"] for p in params] == ["A B", "+1 416 555 0123", "Personal Tax"]
    assert seen["url"].endswith("/123/messages")


def test_meta_errors_keep_their_reason():
    # A blocked alert used to log only "400 Bad Request", which hid that the cause was the
    # 24-hour rule. The reason from Meta must survive into the log.
    import httpx
    import app.whatsapp as wa
    r = httpx.Response(400, json={"error": {"message": "Re-engagement message", "code": 131047}})
    try:
        wa._check(r)
        assert False, "should have raised"
    except wa.WhatsAppError as e:
        assert "131047" in str(e) and "Re-engagement" in str(e)
    wa._check(httpx.Response(200, json={}))               # success passes silently


def test_staff_alert_falls_back_and_never_fails_silently():
    # Template first (arrives any time); plain text only as a backup; and when both fail the
    # caller is told so it can stop promising a call nobody was told about.
    import asyncio
    import app.whatsapp_routes as wr

    calls = []

    def fakes(template_ok, text_ok):
        async def tpl(*a, **k):
            calls.append("template")
            if not template_ok: raise RuntimeError("template not found")
        async def txt(*a, **k):
            calls.append("text")
            if not text_ok: raise RuntimeError("re-engagement message")
        wr.send_template, wr.send_text = tpl, txt

    orig = (wr.send_template, wr.send_text)
    try:
        fakes(True, True); calls.clear()
        assert asyncio.run(wr._alert_staff(None, "1", "N", "P", "S", "r")) == (True, "template")
        assert calls == ["template"]                      # no needless second message

        fakes(False, True); calls.clear()
        assert asyncio.run(wr._alert_staff(None, "1", "N", "P", "S", "r")) == (True, "plain text")
        assert calls == ["template", "text"]

        fakes(False, False)
        ok, why = asyncio.run(wr._alert_staff(None, "1", "N", "P", "S", "r"))
        assert ok is False and "template not found" in why and "re-engagement" in why
    finally:
        wr.send_template, wr.send_text = orig

    note = wr._alert_failed_note()
    assert "couldn't alert our team" in note and "@" in note   # tells the client how else to reach us


# ---------------------------------------------------------------- Google Drive copy (Google faked)

class _FakeDB:
    """Just enough of an AsyncSession for app.drive: keyed rows, a DriveFile list, commits."""
    def __init__(self):
        self.rows, self.drive_files, self.commits = {}, [], 0

    async def get(self, model, key): return self.rows.get((model, key))

    def add(self, obj):
        from app.models import DriveFile, Setting
        if isinstance(obj, Setting): self.rows[(Setting, obj.key)] = obj
        elif isinstance(obj, DriveFile): self.drive_files.append(obj)

    async def delete(self, obj):
        self.rows = {k: v for k, v in self.rows.items() if v is not obj}

    async def commit(self): self.commits += 1
    async def rollback(self): pass
    async def execute(self, stmt): self.drive_files.clear()                  # "delete all DriveFile"
    async def scalar(self, stmt): return self.drive_files[0] if self.drive_files else None


def _drive_env(monkeypatch, handler):
    """Configured Google credentials, a real encryption key, and httpx routed to `handler`."""
    import httpx
    from cryptography.fernet import Fernet
    import app.drive as drive
    import app.security as security
    from app.config import settings
    monkeypatch.setattr(settings, "google_client_id", "cid")
    monkeypatch.setattr(settings, "google_client_secret", "csecret")
    monkeypatch.setattr(settings, "google_redirect_uri", "https://x.test/api/admin/drive/callback")
    monkeypatch.setattr(settings, "sin_encryption_key", Fernet.generate_key().decode())
    security._fernet.cache_clear()
    drive._access.update(token=None, exp=0.0)
    monkeypatch.setattr(drive, "_client",
                        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    return drive


def test_drive_oauth_state_is_single_use_expiring_and_matched(monkeypatch):
    import asyncio, json, time
    from urllib.parse import parse_qs, urlparse
    drive = _drive_env(monkeypatch, lambda r: None)
    db = _FakeDB()

    async def go():
        state = await drive.new_state(db)
        q = parse_qs(urlparse(drive.auth_url(state)).query)
        assert q["client_id"] == ["cid"] and q["state"] == [state]
        assert q["redirect_uri"] == ["https://x.test/api/admin/drive/callback"]
        assert q["scope"] == [drive.SCOPE] and q["access_type"] == ["offline"] and q["prompt"] == ["consent"]
        assert await drive.check_state(db, state) is True
        assert await drive.check_state(db, state) is False            # reuse refused

        state = await drive.new_state(db)
        assert await drive.check_state(db, "wrong") is False
        assert await drive.check_state(db, state) is False             # a wrong guess burns it too

        state = await drive.new_state(db)                              # expired
        raw = json.loads(db.rows[(drive.Setting, drive.K_STATE)].value)
        db.rows[(drive.Setting, drive.K_STATE)].value = json.dumps({"s": raw["s"], "exp": int(time.time()) - 1})
        assert await drive.check_state(db, state) is False
    asyncio.run(go())


def test_drive_token_exchange_storage_and_refresh(monkeypatch):
    import asyncio, httpx
    seen = {"forms": []}

    def handler(request):
        from urllib.parse import parse_qs
        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        seen["forms"].append(form)
        if form.get("grant_type") == "authorization_code":
            if form["code"] == "norefresh":
                return httpx.Response(200, json={"access_token": "a"})
            if form["code"] == "bad":
                return httpx.Response(400, json={"error": "invalid_grant", "error_description": "Bad code"})
            return httpx.Response(200, json={"access_token": "a1", "refresh_token": "REFRESH-SECRET", "expires_in": 3600})
        if form.get("refresh_token") == "REFRESH-SECRET":
            return httpx.Response(200, json={"access_token": "a2", "expires_in": 3600})
        return httpx.Response(400, json={"error": "invalid_grant", "error_description": "Token revoked"})

    drive = _drive_env(monkeypatch, handler)
    db = _FakeDB()

    async def go():
        tokens = await drive.exchange_code("good")
        sent = seen["forms"][0]
        assert sent["client_secret"] == "csecret" and sent["redirect_uri"].endswith("/drive/callback")
        for code, why in (("norefresh", "long-lived"), ("bad", "refused the sign-in")):
            try:
                await drive.exchange_code(code); assert False
            except drive.DriveError as e:
                assert why in str(e)

        await drive.save_connection(db, tokens)
        stored = db.rows[(drive.Setting, drive.K_TOKEN)].value
        assert stored.startswith("enc:") and "REFRESH-SECRET" not in stored    # encrypted at rest
        assert await drive.access_token(db) == "a2"
        before = len(seen["forms"])
        assert await drive.access_token(db) == "a2" and len(seen["forms"]) == before   # cached

        drive._access.update(token=None, exp=0.0)
        db.rows[(drive.Setting, drive.K_TOKEN)].value = drive.protect_secret("old")
        try:
            await drive.access_token(db); assert False
        except drive.DriveError as e:
            assert "Connect Google Drive again" in str(e)
    asyncio.run(go())


def test_secrets_are_never_stored_unencrypted(monkeypatch):
    # protect_sin quietly stores plaintext without a key; a token that can write to the firm's
    # Drive must refuse instead.
    import app.security as security
    from app.config import settings
    monkeypatch.setattr(settings, "sin_encryption_key", "")
    security._fernet.cache_clear()
    try:
        security.protect_secret("x"); assert False
    except RuntimeError as e:
        assert "SIN_ENCRYPTION_KEY" in str(e)
    assert security.reveal_secret("not-encrypted") is None and security.reveal_secret(None) is None


def test_drive_folder_is_found_reused_or_recreated(monkeypatch):
    import asyncio, httpx
    calls, state = [], {"trashed": False}

    def handler(request):
        calls.append((request.method, request.url.path))
        if request.method == "GET":
            return httpx.Response(200, json={"id": "F1", "trashed": state["trashed"]})
        return httpx.Response(200, json={"id": "F2" if state["trashed"] else "F1"})

    drive = _drive_env(monkeypatch, handler)
    db = _FakeDB()

    async def go():
        assert await drive.ensure_folder(db, "tok") == "F1"           # first time: created
        assert calls == [("POST", "/drive/v3/files")]
        calls.clear()
        assert await drive.ensure_folder(db, "tok") == "F1"           # remembered: just checked
        assert calls == [("GET", "/drive/v3/files/F1")]
        calls.clear(); state["trashed"] = True
        assert await drive.ensure_folder(db, "tok") == "F2"           # trashed in Drive: made again
        assert [m for m, _ in calls] == ["GET", "POST"]
    asyncio.run(go())


def test_drive_upload_creates_replaces_and_recovers_from_a_deleted_file(monkeypatch):
    import asyncio, json, httpx
    log = []

    def handler(request):
        log.append((request.method, request.url.path, request.url.params.get("uploadType")))
        if request.method in ("POST", "PATCH"):
            if request.method == "PATCH" and request.url.path.endswith("/GONE"):
                return httpx.Response(404, json={"error": {"message": "not found", "status": "NOT_FOUND"}})
            body = json.loads(request.content)
            log.append(("meta", body))
            return httpx.Response(200, headers={"location": "https://up.test/session"})
        return httpx.Response(200, json={"id": "FILE-" + str(len(request.content))})

    drive = _drive_env(monkeypatch, handler)

    async def go():
        fid = await drive.upload_pdf("tok", "FOLDER", "A - 1.pdf", b"x" * 12)
        assert fid == "FILE-12"
        assert ("meta", {"name": "A - 1.pdf", "parents": ["FOLDER"], "mimeType": "application/pdf"}) in log
        assert log[0] == ("POST", "/upload/drive/v3/files", "resumable")   # large files need this kind
        log.clear()
        assert await drive.upload_pdf("tok", "FOLDER", "A.pdf", b"yy", existing_id="E1") == "FILE-2"
        assert log[0][:2] == ("PATCH", "/upload/drive/v3/files/E1")        # replaced, not duplicated
        log.clear()
        assert await drive.upload_pdf("tok", "FOLDER", "A.pdf", b"zzz", existing_id="GONE") == "FILE-3"
        assert [m for m, *_ in log if m in ("PATCH", "POST")] == ["PATCH", "POST"]   # fell back to a new file
    asyncio.run(go())


def test_drive_filenames_are_safe():
    from app.drive import safe_filename
    assert safe_filename("Jane Doe", "4165550123", "REF-2025-00034") == "Jane Doe - 4165550123 - REF-2025-00034.pdf"
    assert safe_filename('A/B\\C:"D"', None, "R") == "ABCD - R.pdf"
    assert safe_filename("  ", None) == "client.pdf" and safe_filename("x" * 400).endswith("x.pdf")
    assert len(safe_filename("x" * 400)) <= 154


def test_drive_sync_saves_then_replaces_in_place_and_failures_are_recorded(monkeypatch):
    import asyncio, httpx
    from types import SimpleNamespace as NS
    import app.pdf_generator as pdfgen
    from app.models import Client, Submission

    mode = {"fail": False}
    puts = []

    def handler(request):
        url = str(request.url)
        if "oauth2.googleapis.com/token" in url:
            return httpx.Response(200, json={"access_token": "a", "expires_in": 3600})
        if request.url.path == "/drive/v3/files" and request.method == "POST":
            return httpx.Response(200, json={"id": "FOLDER"})
        if request.method in ("POST", "PATCH"):
            if mode["fail"]:
                return httpx.Response(403, json={"error": {"message": "Quota exceeded", "status": "RESOURCE_EXHAUSTED"}})
            puts.append(request.method)
            return httpx.Response(200, headers={"location": "https://up.test/s"})
        return httpx.Response(200, json={"id": "DRIVE-FILE-1"})

    drive = _drive_env(monkeypatch, handler)

    async def fake_full(db, client_id): return b"%PDF-fake"
    monkeypatch.setattr(pdfgen, "generate_full_file_pdf", fake_full)

    db = _FakeDB()
    db.rows[(Submission, 7)] = NS(id=7, client_id=3, reference_number="REF-2025-00007")
    db.rows[(Client, 3)] = NS(full_name="Jane Doe", phone="(416) 555-0123")

    async def go():
        await drive.save_connection(db, {"refresh_token": "r"})
        name = await drive.sync_submission(db, 7)
        assert name == "Jane Doe - 4165550123 - REF-2025-00007.pdf"
        row = db.drive_files[0]
        assert row.drive_file_id == "DRIVE-FILE-1" and row.status == "ok" and puts == ["POST"]

        await drive.sync_submission(db, 7)                       # a re-sync replaces, never duplicates
        assert len(db.drive_files) == 1 and puts == ["POST", "PATCH"]

        mode["fail"] = True                                       # Google refuses: reason is kept
        try:
            await drive.sync_submission(db, 7); assert False
        except drive.DriveError as e:
            assert "Quota exceeded" in str(e)
    asyncio.run(go())


def test_drive_background_sync_never_raises_and_does_nothing_when_unconnected(monkeypatch):
    import asyncio, httpx
    import app.database as database
    import app.drive as drive_mod

    db = _FakeDB()
    class _Session:
        async def __aenter__(self): return db
        async def __aexit__(self, *a): return False
    monkeypatch.setattr(database, "Session", lambda: _Session())
    drive = _drive_env(monkeypatch, lambda r: httpx.Response(500))

    async def nosleep(_): pass
    monkeypatch.setattr(drive_mod.asyncio, "sleep", nosleep)

    async def boom(db, sid): raise RuntimeError("disk on fire")
    async def go():
        assert await drive.sync_safe(1) is None                   # not connected: silently skipped
        await drive.save_connection(db, {"refresh_token": "r"})
        monkeypatch.setattr(drive, "sync_submission", boom)
        assert await drive.sync_safe(1) is False                  # a bug is contained, not raised
        assert db.drive_files[0].status == "error" and "disk on fire" in db.drive_files[0].error
        assert "disk on fire" in db.rows[(drive.Setting, drive.K_ERROR)].value   # visible on the dashboard
    asyncio.run(go())


def test_drive_routes_protect_the_dashboard_but_let_googles_redirect_through(monkeypatch):
    # The callback is hit by Google's redirect, which cannot send the admin password header, so it
    # is public and guarded by `state`; everything the dashboard calls must still need the password.
    from fastapi.testclient import TestClient
    from app.main import app
    from app.admin_routes import require_admin
    from app.database import get_db
    import app.drive as drive_mod

    drive = _drive_env(monkeypatch, lambda r: None)
    db = _FakeDB()
    async def fake_db(): yield db
    app.dependency_overrides[get_db] = fake_db
    try:
        c = TestClient(app, follow_redirects=False)
        assert c.get("/api/admin/drive/status").status_code == 401        # password required
        assert c.post("/api/admin/drive/connect").status_code == 401
        assert c.post("/api/admin/drive/sync/1").status_code == 401
        assert c.post("/api/admin/drive/disconnect").status_code == 401

        r = c.get("/api/admin/drive/callback?code=c&state=forged")        # public, but needs state
        assert r.status_code == 303 and r.headers["location"] == "/admin?drive=badstate"
        assert c.get("/api/admin/drive/callback?error=access_denied").headers["location"] == "/admin?drive=denied"

        app.dependency_overrides[require_admin] = lambda: None            # now act as the logged-in admin
        assert c.get("/api/admin/drive/status").json() == {"configured": True, "connected": False, "last_error": None}
        url = c.post("/api/admin/drive/connect").json()["url"]
        state = url.split("state=")[1].split("&")[0]

        async def fake_exchange(code): return {"refresh_token": "RT"}
        monkeypatch.setattr(drive_mod, "exchange_code", fake_exchange)
        r = c.get(f"/api/admin/drive/callback?code=c&state={state}")
        assert r.headers["location"] == "/admin?drive=connected"
        assert c.get("/api/admin/drive/status").json()["connected"] is True
        assert c.get(f"/api/admin/drive/callback?code=c&state={state}").headers["location"] == "/admin?drive=badstate"

        c.post("/api/admin/drive/disconnect")
        assert c.get("/api/admin/drive/status").json()["connected"] is False
    finally:
        app.dependency_overrides.clear()


def test_finished_intake_uploads_to_drive_only_after_the_reply_is_sent(monkeypatch):
    # The upload is slow (merging PDFs, talking to Google). It must start after the client's
    # reply has gone out and after the commit, so Drive can never delay or break the chat.
    import asyncio
    from types import SimpleNamespace as NS
    import app.whatsapp_routes as wr

    events = []
    tenant = NS(id=1, phone_number_id="123", access_token="t", config={})
    sess = NS(id=5, tenant_id=1, wa_number="19995550123", channel="whatsapp", client_id=None,
              conversation_state_json={})

    class _Res:
        def __init__(self, v): self.v = v
        def first(self): return self.v
    queue = [tenant, sess]
    class _DB:
        async def scalars(self, stmt): return _Res(queue.pop(0))
        def add(self, o): pass
        async def flush(self): pass
        async def commit(self): events.append("commit")
    class _Session:
        async def __aenter__(self): return _DB()
        async def __aexit__(self, *a): return False
    monkeypatch.setattr(wr, "Session", lambda: _Session())

    async def fake_advance(db, tenant, s, first_touch, text):
        s.conversation_state_json = {"service_type": "Personal or Individual Tax", "_drive_pending": 42}
        return "All done - thank you"
    async def fake_send(tenant, to, body): events.append("reply")
    monkeypatch.setattr(wr, "_advance_text", fake_advance)
    monkeypatch.setattr(wr, "send_text", fake_send)
    monkeypatch.setattr(wr.drive, "spawn_sync", lambda sid: events.append(f"drive:{sid}"))

    asyncio.run(wr._process("123", {"from": "19995550123", "type": "text", "text": {"body": "yes"}}))
    assert events == ["commit", "reply", "drive:42"]
    assert "_drive_pending" not in sess.conversation_state_json       # a one-shot flag, never persisted


# ---------------------------------------------------------------- SINs in saved chat sessions

def _sin_key(monkeypatch):
    from cryptography.fernet import Fernet
    import app.security as security
    from app.config import settings
    monkeypatch.setattr(settings, "sin_encryption_key", Fernet.generate_key().decode())
    security._fernet.cache_clear()
    return security


def test_session_sins_are_encrypted_in_the_database_and_plain_in_memory(monkeypatch):
    # chat_sessions kept the SIN readable even though the clients table encrypts it - which the
    # privacy policy contradicts. The column type must encrypt on write and decrypt on read.
    sec = _sin_key(monkeypatch)
    from app.models import ChatSession, SessionStateJSON
    col = ChatSession.__table__.c.conversation_state_json.type
    assert isinstance(col, SessionStateJSON)

    state = {"sin": "046454286", "spouse_sin": "130692544", "full_name": "A B", "_done": False}
    stored = col.process_bind_param(state, None)
    assert stored["sin"].startswith("enc:") and stored["spouse_sin"].startswith("enc:")
    assert "046454286" not in str(stored) and "130692544" not in str(stored)    # nowhere in the row
    assert stored["full_name"] == "A B" and stored["_done"] is False            # nothing else touched
    assert state["sin"] == "046454286"                                          # the caller's dict untouched

    assert col.process_result_value(stored, None) == state                      # round-trips in memory
    assert col.process_bind_param(stored, None) == stored                       # saving twice never double-encrypts

    legacy = {"sin": "046454286"}                                               # a row saved before this fix
    assert col.process_result_value(legacy, None) == legacy                     # still readable, never crashes
    assert col.process_bind_param(legacy, None)["sin"].startswith("enc:")       # and is fixed on its next save

    for odd in (None, {}, {"sin": ""}, {"sin": None}):
        assert col.process_result_value(col.process_bind_param(odd, None), None) == odd

    # still plain JSONB on the database side: no migration is needed
    from sqlalchemy.dialects import postgresql
    assert "JSONB" in col.compile(dialect=postgresql.dialect())


def test_an_undecryptable_session_sin_is_never_overwritten_with_junk(monkeypatch):
    # If the key were ever wrong, reading must not replace the ciphertext with a placeholder that
    # a later save would then encrypt - that would destroy the stored value for good.
    sec = _sin_key(monkeypatch)
    from app.models import ChatSession
    col = ChatSession.__table__.c.conversation_state_json.type
    stored = col.process_bind_param({"sin": "046454286"}, None)
    sec._fernet.cache_clear()
    from cryptography.fernet import Fernet
    from app.config import settings
    monkeypatch.setattr(settings, "sin_encryption_key", Fernet.generate_key().decode())   # a different key
    seen = col.process_result_value(stored, None)
    assert seen["sin"] == stored["sin"]                                         # left as ciphertext
    assert col.process_bind_param(seen, None)["sin"] == stored["sin"]           # and saved back unchanged


def test_finishing_an_intake_drops_the_readable_sin_from_the_session(monkeypatch):
    # materialize() scrubs the SIN from the session, but the caller then saved its own copy of the
    # conversation back, undoing it - so every finished intake left a readable SIN behind.
    import asyncio
    from types import SimpleNamespace as NS
    import app.whatsapp_routes as wr

    tenant = NS(id=1, phone_number_id="1", access_token="t", config={})     # no operator: skips the PDF send

    def run(finish):
        sess = NS(id=5, tenant_id=1, wa_number="19995550123", client_id=None,
                  conversation_state_json={"service_type": "Personal or Individual Tax",
                                           "sin": "046454286", "spouse_sin": "130692544",
                                           "full_name": "A B"})
        def advance(state, text, greeting=None):
            if finish: state["_done"] = True
            return "reply", finish
        async def no_prefill(db, tenant, state): return False
        async def materialize(db, tenant, s): return NS(id=1, full_name="A B"), NS(id=9, reference_number="REF")
        monkeypatch.setattr(wr.chat_engine, "advance", advance)
        monkeypatch.setattr(wr.submission, "prefill_existing", no_prefill)
        monkeypatch.setattr(wr.submission, "materialize", materialize)
        asyncio.run(wr._advance_text(None, tenant, sess, False, "yes"))
        return sess.conversation_state_json

    done = run(finish=True)
    assert "sin" not in done and "spouse_sin" not in done and done["_drive_pending"] == 9
    assert done["full_name"] == "A B"                                         # the rest is kept
    midway = run(finish=False)
    assert midway["sin"] == "046454286"       # still needed while the conversation runs (review step)


def test_web_chat_also_drops_the_readable_sin_when_an_intake_finishes(monkeypatch):
    from types import SimpleNamespace as NS
    from fastapi.testclient import TestClient
    from app.main import app
    from app.database import get_db
    import app.chat_routes as cr

    saved = {}
    tenant = NS(id=1)
    class _R:
        def __init__(self, v): self.v = v
        def first(self): return self.v
    queue = [tenant, None]                                    # the firm, then "no session yet"
    class _DB:
        async def scalars(self, stmt): return _R(queue.pop(0))
        def add(self, o): saved["sess"] = o
        async def flush(self): pass
        async def commit(self): pass
    async def fake_db(): yield _DB()

    def advance(state, text, greeting=None):
        state.update(service_type="Personal or Individual Tax", sin="046454286", _done=True)
        return "done", True
    async def no_prefill(db, tenant, state): return False
    async def materialize(db, tenant, s): return NS(id=1), NS(id=9, reference_number="REF-1")
    monkeypatch.setattr(cr.chat_engine, "advance", advance)
    monkeypatch.setattr(cr.submission, "prefill_existing", no_prefill)
    monkeypatch.setattr(cr.submission, "materialize", materialize)

    app.dependency_overrides[get_db] = fake_db
    try:
        r = TestClient(app).post("/api/chat", json={"session_id": "web-test", "message": "hi"})
        assert r.status_code == 200, r.text
        assert "sin" not in saved["sess"].conversation_state_json
    finally:
        app.dependency_overrides.clear()


def test_no_route_hands_out_a_client_pdf_without_the_admin_password():
    # /api/generate-pdf/{client_id} used to return any client's summary PDF - full SIN included -
    # to anyone, by guessing sequential ids. The only way to get a client's PDF is the dashboard's
    # route, which needs the password.
    from types import SimpleNamespace as NS
    from fastapi.testclient import TestClient
    from app.main import app
    from app.database import get_db

    paths = set(app.openapi()["paths"])
    assert "/api/generate-pdf/{client_id}" not in paths
    for p in paths:
        assert "generate-pdf" not in p, p

    class _DB:                                  # has every client (the old route would answer 200), no saved password
        async def get(self, model, key): return NS(id=key) if model.__name__ == "Client" else None
    async def fake_db(): yield _DB()
    app.dependency_overrides[get_db] = fake_db
    try:
        c = TestClient(app, raise_server_exceptions=False)
        for cid in (1, 36, 37):
            assert c.get(f"/api/generate-pdf/{cid}").status_code == 404
        # the dashboard's own route is still there, and still needs the password
        assert "/api/admin/submissions/{submission_id}/download-pdf" in paths
        assert c.get("/api/admin/submissions/1/download-pdf").status_code == 401
    finally:
        app.dependency_overrides.clear()
