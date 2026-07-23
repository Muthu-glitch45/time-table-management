from flask import Flask, render_template, request, redirect, url_for
import sqlite3
import os
import json
import random

app = Flask(__name__)

DATABASE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'database.db')

DAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri']
PERIODS = list(range(1, 8))


def get_db():
    """Get a database connection."""
    conn = sqlite3.connect(DATABASE)
    conn.row_factory = sqlite3.Row
    return conn


def create_tables():
    """Create all necessary tables when the server starts."""
    conn = get_db()
    cursor = conn.cursor()

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS teachers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            department TEXT NOT NULL
        )
    ''')

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS rooms (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            number TEXT NOT NULL,
            capacity INTEGER NOT NULL,
            type TEXT NOT NULL
        )
    ''')

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS subjects (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            department TEXT NOT NULL,
            type TEXT NOT NULL
        )
    ''')

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS batches (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            department TEXT NOT NULL
        )
    ''')

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS timings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            period_number INTEGER NOT NULL,
            start_time TEXT NOT NULL,
            end_time TEXT NOT NULL
        )
    ''')

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS breaks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            lunch_period INTEGER NOT NULL,
            interval_period INTEGER NOT NULL
        )
    ''')

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS constraints (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            teacher_id INTEGER NOT NULL,
            max_consecutive INTEGER NOT NULL DEFAULT 2,
            max_daily INTEGER NOT NULL DEFAULT 5,
            day TEXT NOT NULL,
            period INTEGER NOT NULL,
            is_unavailable INTEGER NOT NULL DEFAULT 0,
            FOREIGN KEY (teacher_id) REFERENCES teachers(id)
        )
    ''')

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS timetable (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            batch_id INTEGER NOT NULL,
            teacher_id INTEGER NOT NULL,
            subject_id INTEGER NOT NULL,
            room_id INTEGER NOT NULL,
            day TEXT NOT NULL,
            period INTEGER NOT NULL,
            FOREIGN KEY (batch_id) REFERENCES batches(id),
            FOREIGN KEY (teacher_id) REFERENCES teachers(id),
            FOREIGN KEY (subject_id) REFERENCES subjects(id),
            FOREIGN KEY (room_id) REFERENCES rooms(id)
        )
    ''')

    conn.commit()
    conn.close()


# ══════════════════════════════════════════════════════════════════
#  PHASE 3: THE BACKTRACKING SOLVER
# ══════════════════════════════════════════════════════════════════

def run_solver():
    """
    Generate a timetable using a backtracking algorithm.
    Returns a dict with 'success' (bool), 'message' (str), and 'iterations' (int).
    """
    conn = get_db()

    # ── Preparatory Step: Fetch ALL data ──────────────────────────
    teachers_list = [dict(r) for r in conn.execute('SELECT * FROM teachers').fetchall()]
    rooms_list    = [dict(r) for r in conn.execute('SELECT * FROM rooms').fetchall()]
    subjects_list = [dict(r) for r in conn.execute('SELECT * FROM subjects').fetchall()]
    batches_list  = [dict(r) for r in conn.execute('SELECT * FROM batches').fetchall()]
    timings_list  = [dict(r) for r in conn.execute('SELECT * FROM timings ORDER BY period_number').fetchall()]

    breaks_row = conn.execute('SELECT * FROM breaks LIMIT 1').fetchone()
    lunch_period    = breaks_row['lunch_period'] if breaks_row else 4
    interval_period = breaks_row['interval_period'] if breaks_row else 2
    break_periods   = {lunch_period, interval_period}

    # Build constraints_dict  {teacher_id: {max_consecutive, max_daily, unavailable}}
    constraints_dict = {}
    for c in conn.execute('SELECT * FROM constraints').fetchall():
        tid = c['teacher_id']
        if tid not in constraints_dict:
            constraints_dict[tid] = {
                'max_consecutive': c['max_consecutive'],
                'max_daily': c['max_daily'],
                'unavailable': set()
            }
        if c['is_unavailable']:
            constraints_dict[tid]['unavailable'].add((c['day'], c['period']))

    conn.close()

    # ── Validation ────────────────────────────────────────────────
    if not teachers_list:
        return {'success': False, 'message': 'No teachers found. Add teachers in Setup first.', 'iterations': 0}
    if not rooms_list:
        return {'success': False, 'message': 'No rooms found. Add rooms in Setup first.', 'iterations': 0}
    if not subjects_list:
        return {'success': False, 'message': 'No subjects found. Add subjects in Setup first.', 'iterations': 0}
    if not batches_list:
        return {'success': False, 'message': 'No batches found. Add batches in Setup first.', 'iterations': 0}

    # ── Pre-compute department-based mappings ─────────────────────
    # Subjects available for each batch (matched by department)
    batch_subjects = {}
    for batch in batches_list:
        batch_subjects[batch['id']] = [
            s for s in subjects_list if s['department'] == batch['department']
        ]

    # Teachers who can teach each subject (matched by department)
    subject_teachers = {}
    for subj in subjects_list:
        subject_teachers[subj['id']] = [
            t for t in teachers_list if t['department'] == subj['department']
        ]

    # Rooms grouped by type
    theory_rooms = [r for r in rooms_list if r['type'] == 'Theory']
    lab_rooms    = [r for r in rooms_list if r['type'] == 'Lab']

    # Filter to batches that actually have matching subjects
    valid_batches = [b for b in batches_list if batch_subjects.get(b['id'])]
    if not valid_batches:
        return {
            'success': False,
            'message': 'No batch has subjects in a matching department. Ensure departments match between batches and subjects.',
            'iterations': 0
        }

    # ── Step 1: Build the Master Slot List ────────────────────────
    #   A flat list of (day, period) pairs, skipping break periods.
    day_period_slots = []
    for day in DAYS:
        for period in range(1, 8):
            if period in break_periods:
                continue
            day_period_slots.append({'day': day, 'period': period})

    slots_per_week = len(day_period_slots)

    # Build the complete slot list: one entry per (batch, day, period).
    # Batch-first ordering makes lab double-period handling simple
    # because consecutive periods for the same batch are adjacent.
    all_slots = []
    for batch in valid_batches:
        for slot in day_period_slots:
            all_slots.append({
                'batch_id': batch['id'],
                'day': slot['day'],
                'period': slot['period']
            })

    # ── Compute per-batch subject quotas ──────────────────────────
    #   Distribute the available weekly slots evenly among subjects.
    batch_subject_quota = {}
    for batch in valid_batches:
        subjs = batch_subjects[batch['id']]
        n = len(subjs)
        base_quota  = slots_per_week // n
        remainder   = slots_per_week % n

        for i, s in enumerate(subjs):
            q = base_quota + (1 if i < remainder else 0)
            # Lab subjects need even quotas (each session = 2 consecutive periods)
            if s['type'] == 'Lab' and q % 2 != 0:
                q = max(2, q - 1)
            batch_subject_quota[(batch['id'], s['id'])] = q

        # Re-balance: if lab rounding removed slots, give them to theory subjects
        total = sum(batch_subject_quota.get((batch['id'], s['id']), 0) for s in subjs)
        theory_subjs = [s for s in subjs if s['type'] == 'Theory']
        diff = slots_per_week - total
        for i in range(diff):
            if theory_subjs:
                ts = theory_subjs[i % len(theory_subjs)]
                batch_subject_quota[(batch['id'], ts['id'])] += 1

    # ── Step 2: Build the Assignment Grid ─────────────────────────
    #   grid[batch_id][day][period] = {teacher_id, subject_id, room_id} or None
    grid = {}
    for batch in valid_batches:
        grid[batch['id']] = {}
        for day in DAYS:
            grid[batch['id']][day] = {}
            for period in range(1, 8):
                grid[batch['id']][day][period] = None

    # Track how many periods each subject has been assigned per batch
    subject_count = {}
    for batch in valid_batches:
        for subj in batch_subjects[batch['id']]:
            subject_count[(batch['id'], subj['id'])] = 0

    # ── Constraint-check helpers ──────────────────────────────────

    def teacher_busy_at(tid, day, period):
        """Rule 1: Is this teacher already assigned to ANY batch at this day+period?"""
        for bid in grid:
            cell = grid[bid][day].get(period)
            if cell and cell['teacher_id'] == tid:
                return True
        return False

    def room_busy_at(rid, day, period):
        """Rule 2: Is this room already used by ANY batch at this day+period?"""
        for bid in grid:
            cell = grid[bid][day].get(period)
            if cell and cell['room_id'] == rid:
                return True
        return False

    def teacher_consecutive_count(tid, day, period):
        """Rule 4: Count how many consecutive periods this teacher already has
        immediately before `period` on `day` (looking backwards)."""
        count = 0
        for p in range(period - 1, 0, -1):
            if p in break_periods:
                break  # Break resets the streak
            found = False
            for bid in grid:
                cell = grid[bid][day].get(p)
                if cell and cell['teacher_id'] == tid:
                    found = True
                    break
            if found:
                count += 1
            else:
                break
        return count

    def teacher_daily_total(tid, day):
        """Rule 5: Total periods this teacher has on `day` across all batches."""
        count = 0
        for bid in grid:
            for p in range(1, 8):
                cell = grid[bid][day].get(p)
                if cell and cell['teacher_id'] == tid:
                    count += 1
        return count

    def teacher_unavailable(tid, day, period):
        """Rule 6: Did the teacher mark this day+period as unavailable?"""
        tc = constraints_dict.get(tid)
        return tc is not None and (day, period) in tc['unavailable']

    # ── Step 3: The Backtracking Function ─────────────────────────

    MAX_ITERATIONS = 500_000
    iterations = [0]

    def solve(slot_index):
        iterations[0] += 1
        if iterations[0] > MAX_ITERATIONS:
            return False

        # Base Case: all slots filled → timetable complete
        if slot_index >= len(all_slots):
            return True

        slot = all_slots[slot_index]
        batch_id = slot['batch_id']
        day      = slot['day']
        period   = slot['period']

        # If this cell was already filled by a lab double-period, skip ahead
        if grid[batch_id][day][period] is not None:
            return solve(slot_index + 1)

        # Get subjects for this batch, randomised for solution variety
        subjs = list(batch_subjects.get(batch_id, []))
        random.shuffle(subjs)

        for subj in subjs:
            sid       = subj['id']
            room_type = subj['type']
            is_lab    = (room_type == 'Lab')

            # ── Quota check ──
            key     = (batch_id, sid)
            current = subject_count.get(key, 0)
            needed  = 2 if is_lab else 1
            quota   = batch_subject_quota.get(key, 0)
            if current + needed > quota:
                continue

            # ── Rule 3: Lab Double Period ──
            if is_lab:
                next_period = period + 1
                # Can't straddle into period > 7 or a break
                if next_period > 7 or next_period in break_periods:
                    continue
                # Next cell must be empty
                if grid[batch_id][day][next_period] is not None:
                    continue

            # Try each teacher that can teach this subject
            teachers = list(subject_teachers.get(sid, []))
            random.shuffle(teachers)

            for teacher in teachers:
                tid = teacher['id']
                tc  = constraints_dict.get(tid, {
                    'max_consecutive': 2, 'max_daily': 5, 'unavailable': set()
                })

                # ── Rule 1: Teacher Overlap ──
                if teacher_busy_at(tid, day, period):
                    continue

                # ── Rule 6: Unavailability ──
                if teacher_unavailable(tid, day, period):
                    continue

                # ── Rule 4: Max Consecutive ──
                consec = teacher_consecutive_count(tid, day, period)
                if consec >= tc['max_consecutive']:
                    continue

                # ── Rule 5: Max Daily ──
                daily = teacher_daily_total(tid, day)
                if daily + needed > tc['max_daily']:
                    continue

                # Lab: also validate the NEXT period for this teacher
                if is_lab:
                    if teacher_busy_at(tid, day, next_period):
                        continue
                    if teacher_unavailable(tid, day, next_period):
                        continue

                # Try each room of the required type
                rooms = lab_rooms if is_lab else theory_rooms
                for room in rooms:
                    rid = room['id']

                    # ── Rule 2: Room Overlap ──
                    if room_busy_at(rid, day, period):
                        continue
                    if is_lab and room_busy_at(rid, day, next_period):
                        continue

                    # ═══ ALL RULES PASS — Assign ═══
                    assignment = {
                        'teacher_id': tid,
                        'subject_id': sid,
                        'room_id': rid
                    }

                    grid[batch_id][day][period] = assignment
                    subject_count[key] = current + 1

                    if is_lab:
                        grid[batch_id][day][next_period] = assignment
                        subject_count[key] = current + 2

                    # ── Recursive call ──
                    if solve(slot_index + 1):
                        return True

                    # ── Backtrack: undo assignment ──
                    grid[batch_id][day][period] = None
                    if is_lab:
                        grid[batch_id][day][next_period] = None
                    subject_count[key] = current

        # Dead-end: no valid subject/teacher/room for this slot
        return False

    # ── Run the solver ────────────────────────────────────────────
    import time as _time
    t_start = _time.time()
    random.seed()
    success = solve(0)
    t_elapsed = _time.time() - t_start

    # ── Step 4: Store the output ──────────────────────────────────
    if success:
        conn = get_db()
        conn.execute('DELETE FROM timetable')
        filled = 0
        for batch_id in grid:
            for day in grid[batch_id]:
                for period in grid[batch_id][day]:
                    cell = grid[batch_id][day][period]
                    if cell:
                        conn.execute(
                            'INSERT INTO timetable (batch_id, teacher_id, subject_id, room_id, day, period) '
                            'VALUES (?, ?, ?, ?, ?, ?)',
                            (batch_id, cell['teacher_id'], cell['subject_id'],
                             cell['room_id'], day, period)
                        )
                        filled += 1
        conn.commit()
        conn.close()

        # ── Print text grid to terminal console ──────────────────
        # Build name-lookup dicts
        subj_names = {s['id']: s['name'] for s in subjects_list}
        teacher_names = {t['id']: t['name'] for t in teachers_list}
        room_names = {r['id']: r['number'] for r in rooms_list}
        batch_names = {b['id']: b['name'] for b in valid_batches}

        print()
        print('=' * 80)
        print(f'  TIMETABLE GENERATED  |  {t_elapsed:.2f}s  |  {iterations[0]} iterations  |  {filled} slots')
        print('=' * 80)

        for batch in valid_batches:
            bid = batch['id']
            print(f'\n  Batch: {batch_names[bid]} ({batch["department"]})')
            print('  ' + '-' * 76)

            # Header row: periods
            header = f'  {"Day":>5} |'
            for p in range(1, 8):
                if p in break_periods:
                    label = 'LUNCH' if p == lunch_period else 'BREAK'
                    header += f' {label:^14} |'
                else:
                    header += f' {"P" + str(p):^14} |'
            print(header)
            print('  ' + '-' * 76)

            # Data rows
            for day in DAYS:
                row = f'  {day:>5} |'
                for p in range(1, 8):
                    if p in break_periods:
                        label = '---'
                        row += f' {label:^14} |'
                    else:
                        cell = grid[bid][day][p]
                        if cell:
                            sname = subj_names.get(cell['subject_id'], '?')
                            # Abbreviate: first 8 chars
                            short = sname[:8]
                            tname = teacher_names.get(cell['teacher_id'], '?')
                            tshort = tname.split()[-1][:6] if tname else '?'
                            label = f'{short}/{tshort}'
                            row += f' {label:^14} |'
                        else:
                            row += f' {"--":^14} |'
                print(row)

            print('  ' + '-' * 76)

        print()
        print('=' * 80)
        print()

        return {
            'success': True,
            'message': (
                f'Timetable generated successfully in {t_elapsed:.2f}s! '
                f'{filled} slots filled across {len(valid_batches)} batch(es).'
            ),
            'iterations': iterations[0],
            'filled': filled,
            'batches': len(valid_batches)
        }
    else:
        if iterations[0] >= MAX_ITERATIONS:
            detail = 'Search limit reached -- the problem may be too large.'
        else:
            detail = 'No valid arrangement exists with the current data.'
        return {
            'success': False,
            'message': f'Could not generate a valid timetable. {detail} Try adding more teachers/rooms or relaxing constraints.',
            'iterations': iterations[0]
        }


# ══════════════════════════════════════════════════════════════════
#  ROUTES
# ══════════════════════════════════════════════════════════════════

@app.route('/')
@app.route('/setup')
def setup():
    conn = get_db()
    teachers = conn.execute('SELECT * FROM teachers ORDER BY id DESC').fetchall()
    rooms = conn.execute('SELECT * FROM rooms ORDER BY id DESC').fetchall()
    subjects = conn.execute('SELECT * FROM subjects ORDER BY id DESC').fetchall()
    batches = conn.execute('SELECT * FROM batches ORDER BY id DESC').fetchall()

    # Load saved timings
    timings = {}
    for row in conn.execute('SELECT * FROM timings ORDER BY period_number').fetchall():
        timings[row['period_number']] = {
            'start_time': row['start_time'],
            'end_time': row['end_time']
        }

    # Load saved breaks
    breaks_row = conn.execute('SELECT * FROM breaks ORDER BY id DESC LIMIT 1').fetchone()
    saved_breaks = {
        'lunch_period': breaks_row['lunch_period'] if breaks_row else 4,
        'interval_period': breaks_row['interval_period'] if breaks_row else 2
    }

    # Load saved constraints (keyed by teacher_id)
    constraints_raw = conn.execute('SELECT * FROM constraints').fetchall()
    constraints = {}
    for c in constraints_raw:
        tid = c['teacher_id']
        if tid not in constraints:
            constraints[tid] = {
                'max_consecutive': c['max_consecutive'],
                'max_daily': c['max_daily'],
                'unavailable': set()
            }
        if c['is_unavailable']:
            constraints[tid]['unavailable'].add((c['day'], c['period']))

    constraints_json = {}
    for tid, data in constraints.items():
        constraints_json[tid] = {
            'max_consecutive': data['max_consecutive'],
            'max_daily': data['max_daily'],
            'unavailable': list(data['unavailable'])
        }

    conn.close()
    return render_template('setup.html',
                           teachers=teachers,
                           rooms=rooms,
                           subjects=subjects,
                           batches=batches,
                           timings=timings,
                           saved_breaks=saved_breaks,
                           constraints=constraints_json,
                           days=DAYS,
                           periods=PERIODS)


# --- Add Routes ---

@app.route('/add_teacher', methods=['POST'])
def add_teacher():
    name = request.form.get('name', '').strip()
    department = request.form.get('department', '').strip()
    if name and department:
        conn = get_db()
        conn.execute('INSERT INTO teachers (name, department) VALUES (?, ?)',
                     (name, department))
        conn.commit()
        conn.close()
    return redirect(url_for('setup'))


@app.route('/add_room', methods=['POST'])
def add_room():
    number = request.form.get('number', '').strip()
    capacity = request.form.get('capacity', '0').strip()
    room_type = request.form.get('type', '').strip()
    if number and capacity and room_type:
        conn = get_db()
        conn.execute('INSERT INTO rooms (number, capacity, type) VALUES (?, ?, ?)',
                     (number, int(capacity), room_type))
        conn.commit()
        conn.close()
    return redirect(url_for('setup'))


@app.route('/add_subject', methods=['POST'])
def add_subject():
    name = request.form.get('name', '').strip()
    department = request.form.get('department', '').strip()
    subject_type = request.form.get('type', '').strip()
    if name and department and subject_type:
        conn = get_db()
        conn.execute('INSERT INTO subjects (name, department, type) VALUES (?, ?, ?)',
                     (name, department, subject_type))
        conn.commit()
        conn.close()
    return redirect(url_for('setup'))


@app.route('/add_batch', methods=['POST'])
def add_batch():
    name = request.form.get('name', '').strip()
    department = request.form.get('department', '').strip()
    if name and department:
        conn = get_db()
        conn.execute('INSERT INTO batches (name, department) VALUES (?, ?)',
                     (name, department))
        conn.commit()
        conn.close()
    return redirect(url_for('setup'))


# --- Delete Routes ---

@app.route('/delete/<string:table>/<int:item_id>', methods=['POST'])
def delete_item(table, item_id):
    allowed_tables = {'teachers', 'rooms', 'subjects', 'batches'}
    if table in allowed_tables:
        conn = get_db()
        conn.execute(f'DELETE FROM {table} WHERE id = ?', (item_id,))
        if table == 'teachers':
            conn.execute('DELETE FROM constraints WHERE teacher_id = ?', (item_id,))
        conn.commit()
        conn.close()
    return redirect(url_for('setup'))


# --- Save Timings & Constraints ---

@app.route('/save_timings_constraints', methods=['POST'])
def save_timings_constraints():
    conn = get_db()
    cursor = conn.cursor()

    cursor.execute('DELETE FROM timings')
    for p in PERIODS:
        start = request.form.get(f'start_time_{p}', '').strip()
        end = request.form.get(f'end_time_{p}', '').strip()
        if start and end:
            cursor.execute(
                'INSERT INTO timings (period_number, start_time, end_time) VALUES (?, ?, ?)',
                (p, start, end)
            )

    cursor.execute('DELETE FROM breaks')
    lunch = request.form.get('lunch_period', '4')
    interval = request.form.get('interval_period', '2')
    cursor.execute(
        'INSERT INTO breaks (lunch_period, interval_period) VALUES (?, ?)',
        (int(lunch), int(interval))
    )

    cursor.execute('DELETE FROM constraints')
    teachers = conn.execute('SELECT id FROM teachers').fetchall()
    for teacher in teachers:
        tid = teacher['id']
        max_consec = request.form.get(f'max_consecutive_{tid}', '2')
        max_daily = request.form.get(f'max_daily_{tid}', '5')
        for day in DAYS:
            for period in PERIODS:
                checkbox_name = f'unavail_{tid}_{day}_{period}'
                is_unavailable = 1 if request.form.get(checkbox_name) else 0
                cursor.execute(
                    'INSERT INTO constraints (teacher_id, max_consecutive, max_daily, day, period, is_unavailable) VALUES (?, ?, ?, ?, ?, ?)',
                    (tid, int(max_consec), int(max_daily), day, period, is_unavailable)
                )

    conn.commit()
    conn.close()
    return redirect(url_for('setup'))


# --- Generate ---

@app.route('/generate', methods=['GET', 'POST'])
def generate():
    conn = get_db()
    stats = {
        'teachers': conn.execute('SELECT COUNT(*) as c FROM teachers').fetchone()['c'],
        'rooms':    conn.execute('SELECT COUNT(*) as c FROM rooms').fetchone()['c'],
        'subjects': conn.execute('SELECT COUNT(*) as c FROM subjects').fetchone()['c'],
        'batches':  conn.execute('SELECT COUNT(*) as c FROM batches').fetchone()['c'],
        'existing': conn.execute('SELECT COUNT(*) as c FROM timetable').fetchone()['c'],
    }
    conn.close()

    result = None
    if request.method == 'POST':
        result = run_solver()

    return render_template('generate.html', stats=stats, result=result)


@app.route('/view')
def view():
    conn = get_db()
    batches = [dict(r) for r in conn.execute('SELECT * FROM batches ORDER BY name').fetchall()]
    teachers = [dict(r) for r in conn.execute('SELECT * FROM teachers ORDER BY name').fetchall()]
    rooms = [dict(r) for r in conn.execute('SELECT * FROM rooms ORDER BY number').fetchall()]
    timings = {r['period_number']: dict(r) for r in conn.execute('SELECT * FROM timings ORDER BY period_number').fetchall()}
    
    breaks_row = conn.execute('SELECT * FROM breaks LIMIT 1').fetchone()
    saved_breaks = {
        'lunch_period': breaks_row['lunch_period'] if breaks_row else 4,
        'interval_period': breaks_row['interval_period'] if breaks_row else 2
    }

    view_type = request.args.get('type', 'batch')  # 'batch', 'teacher', or 'room'
    view_id = request.args.get('id', type=int)

    # Set default view_id if not provided
    if not view_id:
        if view_type == 'batch' and batches:
            view_id = batches[0]['id']
        elif view_type == 'teacher' and teachers:
            view_id = teachers[0]['id']
        elif view_type == 'room' and rooms:
            view_id = rooms[0]['id']

    timetable_grid = {day: {p: None for p in PERIODS} for day in DAYS}
    selected_entity = None

    if view_id:
        if view_type == 'batch':
            selected_entity = next((b for b in batches if b['id'] == view_id), None)
            where_clause = "t.batch_id = ?"
        elif view_type == 'teacher':
            selected_entity = next((tc for tc in teachers if tc['id'] == view_id), None)
            where_clause = "t.teacher_id = ?"
        elif view_type == 'room':
            selected_entity = next((r for r in rooms if r['id'] == view_id), None)
            where_clause = "t.room_id = ?"

        if selected_entity:
            query = f'''
                SELECT t.*, 
                       b.name as batch_name, 
                       tc.name as teacher_name, 
                       s.name as subject_name, s.type as subject_type,
                       r.number as room_number
                FROM timetable t
                JOIN batches b ON t.batch_id = b.id
                JOIN teachers tc ON t.teacher_id = tc.id
                JOIN subjects s ON t.subject_id = s.id
                JOIN rooms r ON t.room_id = r.id
                WHERE {where_clause}
            '''
            rows = conn.execute(query, (view_id,)).fetchall()
            for r in rows:
                day = r['day']
                p = r['period']
                if day in timetable_grid and p in timetable_grid[day]:
                    timetable_grid[day][p] = dict(r)

    total_generated = conn.execute('SELECT COUNT(*) as c FROM timetable').fetchone()['c']
    conn.close()

    return render_template('view.html',
                           batches=batches,
                           teachers=teachers,
                           rooms=rooms,
                           timings=timings,
                           saved_breaks=saved_breaks,
                           view_type=view_type,
                           view_id=view_id,
                           selected_entity=selected_entity,
                           grid=timetable_grid,
                           days=DAYS,
                           periods=PERIODS,
                           total_generated=total_generated)


# --- Start Server ---

if __name__ == '__main__':
    create_tables()
    app.run(debug=True)
