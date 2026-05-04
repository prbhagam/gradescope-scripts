import pandas as pd
import requests
from fpdf import FPDF
import math
import os
import re
import html
from dotenv import load_dotenv

# --- Configuration ---
load_dotenv()
API_KEY = os.environ.get("CANVAS_API_KEY")
CANVAS_URL = "https://gatech.instructure.com"
COURSE_ID = os.environ.get("COURSE_ID")
QUIZ_ID = os.environ.get("QUIZ_ID")
CSV_FILE_PATH = "canvas_results.csv"
BATCH_SIZE = 20

HEADERS = {"Authorization": f"Bearer {API_KEY}"}

IGNORE_COLUMNS = [
    'name', 'id', 'sis_id', 'section', 'section_id', 'section_sis_id', 
    'submitted', 'attempt', 'n correct', 'n incorrect', 'score'
]

# Physical PDF constraints
MAX_WIDTH = 180 
INDENT_WIDTH = 170 

def brutal_sanitize(text):
    """Sanitizes text, strips weird Canvas whitespace, and chunks long strings."""
    if pd.isna(text) or not text: 
        return ""
        
    text = str(text)
    text = html.unescape(text)
    text = re.sub(r'[^\S\n]+', ' ', text)
    text = text.encode('cp1252', 'replace').decode('cp1252')
    
    safe_lines = []
    for line in text.split('\n'):
        words = line.split(' ')
        safe_words = []
        for w in words:
            if len(w) > 40:
                chunks = [w[i:i+40] for i in range(0, len(w), 40)]
                safe_words.append(' '.join(chunks))
            else:
                safe_words.append(w)
        safe_lines.append(' '.join(safe_words))
        
    return '\n'.join(safe_lines).strip()

def fetch_master_questions():
    print("Connecting to API to fetch master question data...")
    url = f"{CANVAS_URL}/api/v1/courses/{COURSE_ID}/quizzes/{QUIZ_ID}/questions"
    questions = {}
    
    while url:
        response = requests.get(url, headers=HEADERS)
        if response.status_code != 200:
            print(f"API Warning: Failed to fetch questions ({response.status_code}).")
            return {}
            
        for q in response.json():
            qid = str(q['id'])
            q_type = q.get("question_type", "")
            raw_text = re.sub(r'<[^>]+>', '', q.get("question_text", ""))
            
            options = []
            correct_answers = []
            blank_dict = {} # Groups correct answers by their specific blank
            
            for ans in q.get("answers", []):
                ans_text = brutal_sanitize(ans.get("text", ""))
                if ans_text:
                    options.append(ans_text)
                    if ans.get("weight", 0) > 0:
                        correct_answers.append(ans_text)
                        
                        # Capture the specific blank this answer belongs to
                        b_id = ans.get("blank_id", "default_blank")
                        if b_id not in blank_dict:
                            blank_dict[b_id] = []
                        blank_dict[b_id].append(ans_text)
            
            # This preserves the Canvas left-to-right order of the blanks
            correct_answers_grouped = list(blank_dict.values())
            
            questions[qid] = {
                "name": q.get("question_name", f"Question {qid}"),
                "text": brutal_sanitize(raw_text),
                "type": q_type,
                "options": options,
                "correct_answers": correct_answers,
                "correct_answers_grouped": correct_answers_grouped
            }
            
        if "Link" in response.headers:
            links = requests.utils.parse_header_links(response.headers["Link"])
            url = next((link["url"] for link in links if link["rel"] == "next"), None)
        else:
            url = None
    return questions

def calculate_dynamic_heights(df, mapped_columns):
    """Two-Pass System: Calculates max height including granular positional boxes."""
    print("Calculating dynamic geometric layout bounds...")
    measure_pdf = FPDF()
    measure_pdf.add_page()
    measure_pdf.set_font("helvetica", style="", size=10)
    
    heights = {}
    
    for col, q_def in mapped_columns.items():
        is_mc = q_def['type'] in ["multiple_choice_question", "true_false_question", "multiple_answers_question"]
        if is_mc:
            heights[col] = 0 
            continue
            
        max_h = 20 
        is_essay = not q_def['correct_answers']
        is_multi_blank = len(q_def.get('correct_answers_grouped', [])) > 1
        
        for answer in df[col]:
            safe_answer = brutal_sanitize(answer)
            measure_pdf.set_y(10)
            start_y = measure_pdf.get_y()
            
            if is_essay or not safe_answer:
                display_text = safe_answer[:1500] if safe_answer else "[ No Response Provided ]"
                measure_pdf.multi_cell(INDENT_WIDTH - 2, 6, display_text)
            else:
                # POSITIONAL MEASUREMENT
                if is_multi_blank:
                    parts = [p.replace('\\,', ',').strip() for p in re.split(r'(?<!\\),', safe_answer)]
                else:
                    parts = [safe_answer.strip()]
                    
                any_wrong = False
                for i, part in enumerate(parts):
                    measure_pdf.multi_cell(INDENT_WIDTH, 7, part)
                    measure_pdf.ln(2)
                    
                    # Verify positionally
                    if i < len(q_def['correct_answers_grouped']):
                        acceptable = [ca.strip().lower() for ca in q_def['correct_answers_grouped'][i]]
                        if part.lower() not in acceptable:
                            any_wrong = True
                    else:
                        any_wrong = True
                        
                if any_wrong and q_def['correct_answers_grouped']:
                    grouped_strs = [" or ".join(grp) for grp in q_def['correct_answers_grouped']]
                    correct_str = " / ".join(grouped_strs)
                    measure_pdf.multi_cell(INDENT_WIDTH, 5, f"Correct Answer: {correct_str}")
                    
            current_h = measure_pdf.get_y() - start_y
                
            if current_h > max_h:
                max_h = current_h
                
        heights[col] = max_h + 10
        
    return heights

def draw_header(pdf, student_name, student_id, is_template=False):
    safe_name = "" if is_template else brutal_sanitize(student_name)
    safe_id = "" if is_template else brutal_sanitize(student_id)
    
    pdf.set_x(15)
    pdf.set_font("helvetica", style="B", size=14)
    pdf.set_text_color(0, 0, 0)
    pdf.cell(MAX_WIDTH, 10, f"Name: {safe_name}", new_x="LMARGIN", new_y="NEXT")
    pdf.cell(MAX_WIDTH, 10, f"ID: {safe_id}", new_x="LMARGIN", new_y="NEXT")
    
    pdf.set_line_width(0.5)
    pdf.line(15, pdf.get_y(), 195, pdf.get_y())
    pdf.set_line_width(0.2)
    pdf.ln(8)

def draw_question_block(pdf, q_def, answer_text, box_h=30, is_template=False, is_first=False):
    if not is_first:
        pdf.add_page()

    # --- 1. THE QUESTION TEXT ---
    pdf.set_x(15)
    pdf.set_font("helvetica", style="B", size=11)
    pdf.set_text_color(0, 0, 0)
    
    pdf.set_draw_color(220, 220, 220)
    pdf.line(15, pdf.get_y(), 195, pdf.get_y())
    pdf.ln(3)
    
    pdf.multi_cell(MAX_WIDTH, 6, q_def['name'], new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("helvetica", style="", size=10)
    if q_def['text']:
        pdf.multi_cell(MAX_WIDTH, 5, q_def['text'], new_x="LMARGIN", new_y="NEXT")
    pdf.ln(3)

    # --- 2. THE ANSWER RENDERER ---
    pdf.set_x(25)
    is_mc = q_def['type'] in ["multiple_choice_question", "true_false_question", "multiple_answers_question"]
    safe_answer = brutal_sanitize(answer_text)
    
    pdf.set_font("helvetica", style="", size=10)

    # BRANCH A: Multiple Choice / Multiple Select
    if is_mc and q_def['options']:
        for opt in q_def['options']:
            pdf.set_x(25)
            
            if is_template:
                pdf.set_draw_color(200, 200, 200)
                pdf.set_fill_color(250, 250, 250)
                pdf.set_text_color(100, 100, 100)
                pdf.multi_cell(INDENT_WIDTH, 7, f" [   ]  {opt}", border=1, fill=True, new_x="LMARGIN", new_y="NEXT")
            else:
                selected = (opt == safe_answer) or (opt in safe_answer)
                correct = opt in q_def['correct_answers']
                
                if selected and correct:
                    pdf.set_draw_color(60, 179, 113) 
                    pdf.set_fill_color(240, 255, 240) 
                    pdf.set_text_color(0, 50, 0)
                    box_text = f" [ X ]  {opt}"
                elif selected and not correct:
                    pdf.set_draw_color(220, 50, 50) 
                    pdf.set_fill_color(255, 240, 240) 
                    pdf.set_text_color(150, 0, 0)
                    box_text = f" [ X ]  {opt}"
                elif not selected and correct:
                    pdf.set_draw_color(60, 179, 113) 
                    pdf.set_fill_color(255, 255, 255) 
                    pdf.set_text_color(0, 50, 0)
                    box_text = f" [   ]  {opt}"
                else:
                    pdf.set_draw_color(200, 200, 200) 
                    pdf.set_fill_color(255, 255, 255)
                    pdf.set_text_color(100, 100, 100)
                    box_text = f" [   ]  {opt}"
                    
                pdf.multi_cell(INDENT_WIDTH, 7, box_text, border=1, fill=True, new_x="LMARGIN", new_y="NEXT")
            pdf.ln(1)

    # BRANCH B: Free Response / Short Answer / Multiple Blanks
    else:
        is_essay = not q_def['correct_answers'] 
        is_multi_blank = len(q_def.get('correct_answers_grouped', [])) > 1
        start_answer_y = pdf.get_y()
        
        if is_template:
            pdf.set_draw_color(200, 200, 200)
            pdf.set_fill_color(250, 250, 250)
            pdf.rect(25, start_answer_y, INDENT_WIDTH, box_h, style='DF')
            
            pdf.set_xy(25, start_answer_y + 2)
            pdf.set_font("helvetica", style="I", size=10)
            pdf.set_text_color(150, 150, 150)
            pdf.multi_cell(INDENT_WIDTH, 6, "[ Gradescope Answer Region ]", align="C")
        else:
            if not safe_answer:
                pdf.set_draw_color(255, 200, 200)
                pdf.set_fill_color(255, 240, 240)
                pdf.set_text_color(150, 0, 0)
                pdf.rect(25, start_answer_y, INDENT_WIDTH, box_h, style='DF')
                pdf.set_xy(26, start_answer_y + 2)
                pdf.multi_cell(INDENT_WIDTH - 2, 6, "[ No Response Provided ]")
                
            elif is_essay:
                pdf.set_draw_color(150, 150, 150)
                pdf.set_fill_color(245, 245, 245)
                pdf.set_text_color(0, 0, 0)
                pdf.rect(25, start_answer_y, INDENT_WIDTH, box_h, style='DF')
                pdf.set_xy(26, start_answer_y + 2)
                pdf.multi_cell(INDENT_WIDTH - 2, 6, safe_answer[:1500])
                
            else:
                # STRICT POSITIONAL GRADING
                if is_multi_blank:
                    parts = [p.replace('\\,', ',').strip() for p in re.split(r'(?<!\\),', safe_answer)]
                else:
                    # Single blanks should not be split even if the student typed a comma
                    parts = [safe_answer.strip()]
                    
                any_wrong = False
                pdf.set_xy(25, start_answer_y)
                
                for i, part in enumerate(parts):
                    is_correct = False
                    
                    # Enforce strict index matching
                    if i < len(q_def['correct_answers_grouped']):
                        acceptable = [ca.strip().lower() for ca in q_def['correct_answers_grouped'][i]]
                        if part.lower() in acceptable:
                            is_correct = True
                    
                    if is_correct:
                        pdf.set_draw_color(60, 179, 113) # Green 
                        pdf.set_fill_color(240, 255, 240) 
                        pdf.set_text_color(0, 50, 0)
                    else:
                        pdf.set_draw_color(220, 50, 50) # Red
                        pdf.set_fill_color(255, 240, 240) 
                        pdf.set_text_color(150, 0, 0)
                        any_wrong = True
                        
                    pdf.set_x(25)
                    pdf.multi_cell(INDENT_WIDTH, 7, part, border=1, fill=True, new_x="LMARGIN", new_y="NEXT")
                    pdf.ln(2) 
                    
                if any_wrong:
                    pdf.set_x(25)
                    pdf.set_text_color(0, 100, 0)
                    # Support multiple accepted answers per blank via "or"
                    grouped_strs = [" or ".join(grp) for grp in q_def['correct_answers_grouped']]
                    correct_str = " / ".join(grouped_strs)
                    pdf.multi_cell(INDENT_WIDTH, 5, f"Correct Answer: {correct_str}")

        pdf.set_y(start_answer_y + box_h + 10)

    pdf.set_draw_color(0, 0, 0) 

def main():
    if not API_KEY:
        print("ERROR: CANVAS_API_KEY not found in .env file.")
        return

    master_questions = fetch_master_questions()

    print(f"Loading student data from {CSV_FILE_PATH}...")
    try:
        df = pd.read_csv(CSV_FILE_PATH, dtype=str)
    except FileNotFoundError:
        print(f"ERROR: Could not find {CSV_FILE_PATH}.")
        return

    mapped_columns = {} 
    mapped_qids = set()

    for col in df.columns:
        if col.lower() in IGNORE_COLUMNS: continue
        
        match = re.match(r'^(\d+):', str(col))
        if match:
            qid = match.group(1)
            if qid in master_questions and qid not in mapped_qids:
                q_data = master_questions[qid]
                q_data["name"] = re.sub(r'\(\d+(\.\d+)?\s*pts?\)', '', q_data["name"], flags=re.IGNORECASE).strip()
                mapped_columns[col] = q_data
                mapped_qids.add(qid)

    total_subs = len(df)
    print(f"Found {total_subs} valid submissions.")
    
    dynamic_heights = calculate_dynamic_heights(df, mapped_columns)
    
    print("\nGenerating Gradescope master template...")
    pdf = FPDF()
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.add_page()
    draw_header(pdf, "", "", is_template=True) 
    
    for index, (col, q_def) in enumerate(mapped_columns.items()):
        is_first_question = (index == 0)
        draw_question_block(pdf, q_def, "", box_h=dynamic_heights[col], is_template=True, is_first=is_first_question)
        
    pdf.output("gradescope_MASTER_TEMPLATE.pdf")

    print(f"Generating student batches (Size: {BATCH_SIZE})...")
    for batch_index in range(math.ceil(total_subs / BATCH_SIZE)):
        start_idx = batch_index * BATCH_SIZE
        end_idx = min(start_idx + BATCH_SIZE, total_subs)
        batch_df = df.iloc[start_idx:end_idx]
        
        pdf = FPDF()
        pdf.set_auto_page_break(auto=True, margin=15)
        
        for _, row in batch_df.iterrows():
            pdf.add_page()
            student_name = row.get('name', 'Unknown Student')
            student_id = row.get('sis_id', row.get('id', '000000'))
            
            draw_header(pdf, student_name, student_id, is_template=False)
            
            for index, (col, q_def) in enumerate(mapped_columns.items()):
                answer = row[col]
                is_first_question = (index == 0)
                draw_question_block(pdf, q_def, answer, box_h=dynamic_heights[col], is_template=False, is_first=is_first_question)
            
        filename = f"gradescope_batch_{batch_index + 1}.pdf"
        pdf.output(filename)
        print(f"Generated {filename} (Submissions {start_idx + 1} to {end_idx})")

    print("\nFinal Pipeline complete! PDFs are ready for Gradescope.")

if __name__ == "__main__":
    main()