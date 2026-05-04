import requests
from fpdf import FPDF
import os
import re
import html

# --- Configuration ---
CANVAS_URL = "https://gatech.instructure.com"
COURSE_ID = "insert course number here"
QUIZ_ID = "insert quiz id here"
API_KEY = os.environ.get("CANVAS_API_KEY", "YOUR_CANVAS_TOKEN_HERE")

BATCH_SIZE = 75 # Gradescope recommended batch limit
HEADERS = {"Authorization": f"Bearer {API_KEY}"}

def clean_text(raw_html):
    """Strips HTML tags and decodes HTML entities for clean PDF printing."""
    if not raw_html:
        return "No response provided."
    text = html.unescape(raw_html)
    text = re.sub(r'<br\s*/?>', '\n', text)
    text = re.sub(r'<[^>]+>', '', text) # Strip remaining HTML
    return text.strip()

def fetch_master_questions():
    """Fetches the quiz structure to map shuffled answer IDs back to text."""
    print("Fetching master question definitions...")
    url = f"{CANVAS_URL}/api/v1/courses/{COURSE_ID}/quizzes/{QUIZ_ID}/questions"
    
    questions = {}
    while url:
        response = requests.get(url, headers=HEADERS)
        response.raise_for_status()
        
        for q in response.json():
            qid = q['id']
            # Build an answer dictionary mapping answer_id to answer_text
            answer_map = {ans['id']: ans.get('text', '') for ans in q.get('answers', [])}
            
            questions[qid] = {
                "name": q.get("question_name", f"Question {qid}"),
                "type": q.get("question_type"),
                "text": clean_text(q.get("question_text", "")),
                "answer_map": answer_map
            }
            
        # Handle Pagination
        url = None
        if "Link" in response.headers:
            links = requests.utils.parse_header_links(response.headers["Link"])
            for link in links:
                if link.get("rel") == "next":
                    url = link.get("url")
                    break
                    
    return questions

def fetch_canvas_submissions():
    """Fetches paginated quiz submissions and sideloads user profiles."""
    print("Fetching student submissions...")
    url = f"{CANVAS_URL}/api/v1/courses/{COURSE_ID}/quizzes/{QUIZ_ID}/submissions"
    params = {"include[]": ["user", "submission_history"]}
    
    submissions = []
    while url:
        response = requests.get(url, headers=HEADERS, params=params)
        response.raise_for_status()
        data = response.json()
        
        for sub in data.get("quiz_submissions", []):
            user = sub.get("user", {})
            history = sub.get("submission_history", [{}])[0]
            
            # Map their answers by question_id so we aren't reliant on array order
            answers = {ans.get("question_id"): ans for ans in history.get("submission_data", [])}
            
            submissions.append({
                "name": user.get("name", "Unknown Student"),
                "id": user.get("sis_user_id", "000000"),
                "answers": answers
            })
            
        url = None
        if "Link" in response.headers:
            links = requests.utils.parse_header_links(response.headers["Link"])
            for link in links:
                if link.get("rel") == "next":
                    url = link.get("url")
                    params = {}
                    break
                    
    return submissions

def format_student_answer(student_ans, q_def):
    """Parses the student's submission based on the specific Canvas question type."""
    if not student_ans:
        return "[ NO SUBMISSION ]"
        
    q_type = q_def["type"]
    ans_map = q_def["answer_map"]
    
    if q_type in ["multiple_choice_question", "true_false_question"]:
        # Canvas returns the answer_id, we map it to the un-shuffled text
        ans_id = student_ans.get("answer_id")
        return ans_map.get(ans_id, "[ Unknown Selection ]")
        
    elif q_type == "multiple_answers_question":
        # Checkbox questions return an array of answer_ids
        # Wait, canvas actually returns answer_X variables, let's just grab the text
        selected = []
        for key, val in student_ans.items():
            if key.startswith("answer_") and val == "1":
                try:
                    ans_id = int(key.split("_")[1])
                    selected.append(f"- {ans_map.get(ans_id, 'Unknown')}")
                except ValueError:
                    pass
        return "\n".join(selected) if selected else "[ None Selected ]"
        
    elif q_type == "matching_question":
        matches = []
        for match in student_ans.get("match_data", []):
            matches.append(f"{match.get('text', 'Item')} -> {match.get('match_text', 'Match')}")
        return "\n".join(matches)
        
    else:
        # Default for essays, short answers, fill-in-the-blank
        return clean_text(student_ans.get("text", ""))

def create_student_pages(pdf, student, master_questions):
    """Draws the student's submission. Uses flow-layout for varying lengths."""
    pdf.add_page()
    
    # --- HEADER: Fixed Bounding Box for Gradescope AI ---
    pdf.set_font("helvetica", style="B", size=14)
    pdf.cell(0, 10, f"Name: {student['name']}", new_x="LMARGIN", new_y="NEXT")
    pdf.cell(0, 10, f"ID: {student['id']}", new_x="LMARGIN", new_y="NEXT")
    pdf.line(10, pdf.get_y(), 200, pdf.get_y())
    pdf.ln(5)
    
    # --- RENDER QUESTIONS ---
    # We iterate over master_questions so every PDF has the exact same question order,
    # regardless of how Canvas shuffled them for the student.
    for qid, q_def in master_questions.items():
        # Prevent orphans: if near the bottom of the page, push to next page
        if pdf.get_y() > 240: 
            pdf.add_page()

        pdf.set_font("helvetica", style="B", size=11)
        pdf.multi_cell(0, 6, f"{q_def['name']}:\n{q_def['text']}")
        
        pdf.set_font("helvetica", style="", size=10)
        pdf.set_text_color(0, 51, 153) # Dark blue for answers to stand out visually
        
        student_ans = student['answers'].get(qid)
        formatted_ans = format_student_answer(student_ans, q_def)
        
        # Add a slight indent for the answer block
        pdf.set_x(15) 
        pdf.multi_cell(0, 6, formatted_ans)
        
        pdf.set_text_color(0, 0, 0) # Reset to black
        pdf.ln(8) # Space between questions

def generate_blank_template(master_questions, output_path="gradescope_master_template.pdf"):
    """Generates a blank PDF template for Gradescope region mapping."""
    print("Generating Gradescope master template...")
    pdf = FPDF()
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.add_page()
    
    # --- EXACT MATCH: Name and ID Header ---
    # This must perfectly match the create_student_pages() function
    pdf.set_font("helvetica", style="B", size=14)
    pdf.cell(0, 10, "Name: ", new_x="LMARGIN", new_y="NEXT")
    pdf.cell(0, 10, "ID: ", new_x="LMARGIN", new_y="NEXT")
    pdf.line(10, pdf.get_y(), 200, pdf.get_y())
    pdf.ln(5)
    
    # --- RENDER BLANK QUESTIONS ---
    for qid, q_def in master_questions.items():
        if pdf.get_y() > 240: 
            pdf.add_page()

        # Print the Question Title and Text
        pdf.set_font("helvetica", style="B", size=11)
        pdf.multi_cell(0, 6, f"{q_def['name']}:\n{q_def['text']}")
        
        # Create a visual blank space for the template
        pdf.ln(2)
        pdf.set_font("helvetica", style="I", size=9)
        pdf.set_text_color(150, 150, 150) # Light grey text
        pdf.set_x(15)
        pdf.cell(0, 20, "[ Answer Region for Gradescope AI ]", new_x="LMARGIN", new_y="NEXT", align="C")
        
        pdf.set_text_color(0, 0, 0) # Reset to black
        pdf.ln(10) # Space before the next question

    pdf.output(output_path)
    print(f"Template generated successfully: {output_path}")

def main():
    try:
        master_questions = fetch_master_questions()
        generate_blank_template(master_questions)
        submissions = fetch_canvas_submissions()
    except requests.exceptions.RequestException as e:
        print(f"API Error: {e}")
        return

    if not submissions:
        print("No submissions found.")
        return

    # --- BATCHING LOGIC ---
    total_subs = len(submissions)
    print(f"\nProcessing {total_subs} submissions into batches of {BATCH_SIZE}...")
    
    # Slice the submissions list into chunks of BATCH_SIZE
    batches = [submissions[i:i + BATCH_SIZE] for i in range(0, total_subs, BATCH_SIZE)]
    
    for batch_index, current_batch in enumerate(batches):
        pdf = FPDF()
        pdf.set_auto_page_break(auto=True, margin=15)
        
        for student in current_batch:
            create_student_pages(pdf, student, master_questions)
            
        filename = f"gradescope_batch_{batch_index + 1}.pdf"
        pdf.output(filename)
        print(f"Generated {filename} ({len(current_batch)} submissions)")

    print("\nAll batches generated successfully!")

if __name__ == "__main__":
    main()