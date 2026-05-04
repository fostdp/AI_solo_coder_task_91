from datetime import datetime, timedelta
from flask import Flask, render_template, request, jsonify, redirect, url_for
from flask_login import login_user, logout_user, login_required, current_user
from config import Config
from extensions import db, login_manager
import uuid

app = Flask(__name__)
app.config.from_object(Config)
db.init_app(app)
login_manager.init_app(app)
login_manager.login_view = 'login'

from models import User, Seat, Reservation, CheckIn
from models import LongTermApplication, LongTermSeatAssignment, ViolationRecord, UserRestriction

@login_manager.user_loader
def load_user(user_id):
    return User.query.get(int(user_id))

def cleanup_overdue_reservations():
    now = datetime.utcnow()
    grace_period = Config.SIGN_IN_GRACE_PERIOD_MINUTES
    
    sign_in_deadline = now - timedelta(minutes=grace_period)
    overdue_for_checkin = Reservation.query.filter(
        Reservation.status.in_([Reservation.STATUS_PENDING, Reservation.STATUS_CONFIRMED]),
        Reservation.start_time < sign_in_deadline
    ).all()
    
    for res in overdue_for_checkin:
        res.status = Reservation.STATUS_EXPIRED
        
        violation = ViolationRecord(
            user_id=res.user_id,
            reservation_id=res.id,
            violation_type=ViolationRecord.TYPE_NO_SHOW,
            description=f'预约座位 {res.seat.seat_number} 未签到，预约时间: {res.start_time}'
        )
        db.session.add(violation)
        
        user = User.query.get(res.user_id)
        if user:
            consecutive_no_shows = user.get_consecutive_no_shows()
            if consecutive_no_shows >= 3 and not user.is_restricted():
                UserRestriction.create_for_consecutive_no_shows(user.id, days=7)
    
    completed_reservations = Reservation.query.filter(
        Reservation.status.in_([Reservation.STATUS_CHECKED_IN, Reservation.STATUS_CONFIRMED]),
        Reservation.end_time < now
    ).all()
    
    for res in completed_reservations:
        res.status = Reservation.STATUS_COMPLETED
    
    db.session.commit()

def check_long_term_seat_availability(seat_id, check_start, check_end):
    conflicts = LongTermSeatAssignment.query.filter(
        LongTermSeatAssignment.seat_id == seat_id,
        LongTermSeatAssignment.is_active == True,
        LongTermSeatAssignment.start_date < check_end,
        LongTermSeatAssignment.end_date > check_start
    ).first()
    return conflicts is None

@app.route('/')
@login_required
def index():
    return render_template('index.html')

@app.route('/admin')
@login_required
def admin_page():
    if not current_user.is_admin:
        return redirect(url_for('index'))
    return render_template('admin.html')

@app.route('/api/user/info')
@login_required
def get_user_info():
    restriction = current_user.get_active_restriction()
    long_term_seat = None
    if current_user.long_term_seat and current_user.long_term_seat.is_current():
        long_term_seat = {
            'seat_number': current_user.long_term_seat.seat.seat_number,
            'start_date': current_user.long_term_seat.start_date.isoformat(),
            'end_date': current_user.long_term_seat.end_date.isoformat()
        }
    
    return jsonify({
        'id': current_user.id,
        'student_id': current_user.student_id,
        'name': current_user.name,
        'is_admin': current_user.is_admin,
        'is_graduate_student': current_user.is_graduate_student,
        'is_restricted': current_user.is_restricted(),
        'restriction_end': restriction.end_time.isoformat() if restriction else None,
        'consecutive_no_shows': current_user.get_consecutive_no_shows(),
        'long_term_seat': long_term_seat
    })

@app.route('/login', methods=['GET', 'POST'])
def login():
    if current_user.is_authenticated:
        return redirect(url_for('index'))
    
    if request.method == 'POST':
        data = request.get_json() if request.is_json else request.form
        student_id = data.get('student_id')
        password = data.get('password')
        
        user = User.query.filter_by(student_id=student_id).first()
        
        if user is None or not user.check_password(password):
            if request.is_json:
                return jsonify({'success': False, 'message': '学号或密码错误'}), 401
            return render_template('login.html', error='学号或密码错误')
        
        login_user(user)
        if request.is_json:
            return jsonify({
                'success': True, 
                'message': '登录成功', 
                'user': {
                    'id': user.id, 
                    'name': user.name,
                    'is_admin': user.is_admin
                }
            })
        return redirect(url_for('index'))
    
    return render_template('login.html')

@app.route('/logout')
@login_required
def logout():
    logout_user()
    return redirect(url_for('login'))

@app.route('/api/seats')
@login_required
def get_seats():
    seats = Seat.query.filter_by(is_active=True).all()
    return jsonify([{
        'id': seat.id,
        'seat_number': seat.seat_number,
        'row': seat.row,
        'col': seat.col,
        'zone': seat.zone
    } for seat in seats])

@app.route('/api/seats/availability')
@login_required
def get_seats_availability():
    now = datetime.utcnow()
    date_str = request.args.get('date', now.strftime('%Y-%m-%d'))
    target_date = datetime.strptime(date_str, '%Y-%m-%d')
    
    start_of_day = datetime(target_date.year, target_date.month, target_date.day, 0, 0, 0)
    end_of_day = datetime(target_date.year, target_date.month, target_date.day, 23, 59, 59)
    
    cleanup_overdue_reservations()
    
    active_reservations = Reservation.query.filter(
        Reservation.status.in_([Reservation.STATUS_PENDING, Reservation.STATUS_CONFIRMED, Reservation.STATUS_CHECKED_IN]),
        Reservation.start_time <= end_of_day,
        Reservation.end_time >= start_of_day
    ).all()
    
    long_term_assignments = LongTermSeatAssignment.query.filter(
        LongTermSeatAssignment.is_active == True,
        LongTermSeatAssignment.start_date <= end_of_day,
        LongTermSeatAssignment.end_date >= start_of_day
    ).all()
    
    seat_reservations = {}
    for res in active_reservations:
        if res.seat_id not in seat_reservations:
            seat_reservations[res.seat_id] = []
        seat_reservations[res.seat_id].append({
            'start_time': res.start_time.isoformat(),
            'end_time': res.end_time.isoformat(),
            'status': res.status,
            'type': 'short_term'
        })
    
    for assignment in long_term_assignments:
        if assignment.seat_id not in seat_reservations:
            seat_reservations[assignment.seat_id] = []
        seat_reservations[assignment.seat_id].append({
            'start_time': assignment.start_date.isoformat(),
            'end_time': assignment.end_date.isoformat(),
            'status': 'long_term',
            'type': 'long_term',
            'user_name': assignment.user.name
        })
    
    seats = Seat.query.filter_by(is_active=True).all()
    
    return jsonify([{
        'id': seat.id,
        'seat_number': seat.seat_number,
        'row': seat.row,
        'col': seat.col,
        'zone': seat.zone,
        'reservations': seat_reservations.get(seat.id, [])
    } for seat in seats])

@app.route('/api/heatmap')
@login_required
def get_heatmap_data():
    now = datetime.utcnow()
    
    active_reservations = Reservation.query.filter(
        Reservation.status.in_([Reservation.STATUS_CHECKED_IN, Reservation.STATUS_CONFIRMED]),
        Reservation.start_time <= now,
        Reservation.end_time >= now
    ).all()
    
    long_term_assignments = LongTermSeatAssignment.query.filter(
        LongTermSeatAssignment.is_active == True,
        LongTermSeatAssignment.start_date <= now,
        LongTermSeatAssignment.end_date >= now
    ).all()
    
    zone_stats = {'A': {'total': 0, 'occupied': 0, 'long_term': 0},
                  'B': {'total': 0, 'occupied': 0, 'long_term': 0},
                  'C': {'total': 0, 'occupied': 0, 'long_term': 0}}
    
    occupied_seats = set()
    
    for res in active_reservations:
        occupied_seats.add(res.seat_id)
    
    for assignment in long_term_assignments:
        occupied_seats.add(assignment.seat_id)
        seat = Seat.query.get(assignment.seat_id)
        if seat and seat.zone in zone_stats:
            zone_stats[seat.zone]['long_term'] += 1
    
    seats = Seat.query.filter_by(is_active=True).all()
    
    for seat in seats:
        if seat.zone not in zone_stats:
            zone_stats[seat.zone] = {'total': 0, 'occupied': 0, 'long_term': 0}
        zone_stats[seat.zone]['total'] += 1
        if seat.id in occupied_seats:
            zone_stats[seat.zone]['occupied'] += 1
    
    seat_heatmap = []
    for seat in seats:
        is_occupied = seat.id in occupied_seats
        is_long_term = any(a.seat_id == seat.id for a in long_term_assignments)
        
        seat_heatmap.append({
            'id': seat.id,
            'seat_number': seat.seat_number,
            'zone': seat.zone,
            'row': seat.row,
            'col': seat.col,
            'is_occupied': is_occupied,
            'is_long_term': is_long_term
        })
    
    return jsonify({
        'zone_stats': zone_stats,
        'seat_heatmap': seat_heatmap,
        'timestamp': now.isoformat()
    })

@app.route('/api/reserve', methods=['POST'])
@login_required
def reserve_seat():
    if current_user.is_restricted():
        restriction = current_user.get_active_restriction()
        return jsonify({
            'success': False, 
            'message': f'您被限制预约，限制截止时间: {restriction.end_time.strftime("%Y-%m-%d %H:%M")}'
        }), 403
    
    data = request.get_json()
    seat_id = data.get('seat_id')
    start_time_str = data.get('start_time')
    duration = data.get('duration', Config.RESERVATION_DURATION_MINUTES)
    
    if not seat_id or not start_time_str:
        return jsonify({'success': False, 'message': '缺少必要参数'}), 400
    
    try:
        start_time = datetime.fromisoformat(start_time_str.replace('Z', '+00:00'))
    except ValueError:
        return jsonify({'success': False, 'message': '时间格式错误'}), 400
    
    end_time = start_time + timedelta(minutes=duration)
    
    now = datetime.utcnow()
    if start_time < now:
        return jsonify({'success': False, 'message': '不能预约过去的时间'}), 400
    
    seat = Seat.query.get(seat_id)
    if not seat or not seat.is_active:
        return jsonify({'success': False, 'message': '座位不存在或不可用'}), 404
    
    if not check_long_term_seat_availability(seat_id, start_time, end_time):
        return jsonify({'success': False, 'message': '该座位为长期固定座位，不可预约'}), 400
    
    existing_reservations = Reservation.query.filter(
        Reservation.user_id == current_user.id,
        Reservation.status.in_([Reservation.STATUS_PENDING, Reservation.STATUS_CONFIRMED, Reservation.STATUS_CHECKED_IN]),
        Reservation.start_time < end_time,
        Reservation.end_time > start_time
    ).first()
    
    if existing_reservations:
        return jsonify({'success': False, 'message': '您已有重叠的预约'}), 400
    
    if not seat.is_available(start_time, end_time):
        return jsonify({'success': False, 'message': '该时间段座位已被预约'}), 400
    
    qr_code = str(uuid.uuid4())
    reservation = Reservation(
        user_id=current_user.id,
        seat_id=seat_id,
        start_time=start_time,
        end_time=end_time,
        status=Reservation.STATUS_CONFIRMED,
        qr_code=qr_code
    )
    
    db.session.add(reservation)
    db.session.commit()
    
    return jsonify({
        'success': True,
        'message': '预约成功',
        'reservation': {
            'id': reservation.id,
            'seat_number': seat.seat_number,
            'start_time': reservation.start_time.isoformat(),
            'end_time': reservation.end_time.isoformat(),
            'qr_code': qr_code
        }
    })

@app.route('/api/checkin', methods=['POST'])
@login_required
def check_in():
    data = request.get_json()
    qr_code = data.get('qr_code')
    
    if not qr_code:
        return jsonify({'success': False, 'message': '缺少二维码参数'}), 400
    
    reservation = Reservation.query.filter_by(qr_code=qr_code).first()
    
    if not reservation:
        return jsonify({'success': False, 'message': '预约记录不存在'}), 404
    
    if reservation.user_id != current_user.id:
        return jsonify({'success': False, 'message': '这不是您的预约'}), 403
    
    now = datetime.utcnow()
    grace_period = Config.SIGN_IN_GRACE_PERIOD_MINUTES
    grace_end = reservation.start_time + timedelta(minutes=grace_period)
    
    if now < reservation.start_time:
        return jsonify({'success': False, 'message': '还未到签到时间'}), 400
    
    if now > grace_end:
        reservation.status = Reservation.STATUS_EXPIRED
        
        violation = ViolationRecord(
            user_id=reservation.user_id,
            reservation_id=reservation.id,
            violation_type=ViolationRecord.TYPE_NO_SHOW,
            description=f'预约座位 {reservation.seat.seat_number} 未签到，预约时间: {reservation.start_time}'
        )
        db.session.add(violation)
        
        user = User.query.get(reservation.user_id)
        if user:
            consecutive_no_shows = user.get_consecutive_no_shows()
            if consecutive_no_shows >= 3 and not user.is_restricted():
                UserRestriction.create_for_consecutive_no_shows(user.id, days=7)
        
        db.session.commit()
        return jsonify({'success': False, 'message': '签到已超时，预约已取消'}), 400
    
    if reservation.status == Reservation.STATUS_CHECKED_IN:
        return jsonify({'success': False, 'message': '您已签到'}), 400
    
    if reservation.status not in [Reservation.STATUS_CONFIRMED, Reservation.STATUS_PENDING]:
        return jsonify({'success': False, 'message': '预约状态无效'}), 400
    
    check_in = CheckIn(
        reservation_id=reservation.id,
        check_in_time=now,
        is_valid=True
    )
    reservation.status = Reservation.STATUS_CHECKED_IN
    
    db.session.add(check_in)
    db.session.commit()
    
    return jsonify({
        'success': True,
        'message': '签到成功',
        'check_in_time': check_in.check_in_time.isoformat()
    })

@app.route('/api/my-reservations')
@login_required
def get_my_reservations():
    cleanup_overdue_reservations()
    
    reservations = Reservation.query.filter_by(user_id=current_user.id).order_by(
        Reservation.created_at.desc()
    ).all()
    
    return jsonify([{
        'id': res.id,
        'seat_number': res.seat.seat_number,
        'start_time': res.start_time.isoformat(),
        'end_time': res.end_time.isoformat(),
        'status': res.status,
        'qr_code': res.qr_code,
        'created_at': res.created_at.isoformat()
    } for res in reservations])

@app.route('/api/my-violations')
@login_required
def get_my_violations():
    violations = ViolationRecord.query.filter_by(
        user_id=current_user.id
    ).order_by(ViolationRecord.violation_time.desc()).all()
    
    return jsonify([{
        'id': v.id,
        'violation_type': v.violation_type,
        'violation_time': v.violation_time.isoformat(),
        'description': v.description,
        'is_cancelled': v.is_cancelled
    } for v in violations])

@app.route('/api/cancel/<int:reservation_id>', methods=['POST'])
@login_required
def cancel_reservation(reservation_id):
    reservation = Reservation.query.get(reservation_id)
    
    if not reservation:
        return jsonify({'success': False, 'message': '预约不存在'}), 404
    
    if reservation.user_id != current_user.id:
        return jsonify({'success': False, 'message': '这不是您的预约'}), 403
    
    if reservation.status in [Reservation.STATUS_CANCELLED, Reservation.STATUS_EXPIRED, Reservation.STATUS_COMPLETED]:
        return jsonify({'success': False, 'message': '预约已取消或已过期'}), 400
    
    reservation.status = Reservation.STATUS_CANCELLED
    db.session.commit()
    
    return jsonify({'success': True, 'message': '预约已取消'})

@app.route('/api/long-term/apply', methods=['POST'])
@login_required
def apply_long_term_seat():
    data = request.get_json()
    reason = data.get('reason')
    preferred_zone = data.get('preferred_zone')
    start_date_str = data.get('start_date')
    duration_days = data.get('duration_days', 30)
    
    if not reason or not start_date_str:
        return jsonify({'success': False, 'message': '缺少必要参数'}), 400
    
    try:
        start_date = datetime.strptime(start_date_str, '%Y-%m-%d')
    except ValueError:
        return jsonify({'success': False, 'message': '日期格式错误'}), 400
    
    now = datetime.utcnow()
    if start_date < datetime(now.year, now.month, now.day):
        return jsonify({'success': False, 'message': '开始日期不能早于今天'}), 400
    
    end_date = start_date + timedelta(days=duration_days)
    
    existing_pending = LongTermApplication.query.filter(
        LongTermApplication.user_id == current_user.id,
        LongTermApplication.status == LongTermApplication.STATUS_PENDING
    ).first()
    
    if existing_pending:
        return jsonify({'success': False, 'message': '您已有待审核的申请'}), 400
    
    existing_active = LongTermSeatAssignment.query.filter(
        LongTermSeatAssignment.user_id == current_user.id,
        LongTermSeatAssignment.is_active == True,
        LongTermSeatAssignment.end_date > start_date
    ).first()
    
    if existing_active:
        return jsonify({'success': False, 'message': '您已有有效的长期座位分配'}), 400
    
    application = LongTermApplication(
        user_id=current_user.id,
        reason=reason,
        preferred_zone=preferred_zone,
        start_date=start_date,
        end_date=end_date,
        status=LongTermApplication.STATUS_PENDING
    )
    
    db.session.add(application)
    db.session.commit()
    
    return jsonify({
        'success': True,
        'message': '申请已提交，请等待管理员审核',
        'application': {
            'id': application.id,
            'start_date': start_date.isoformat(),
            'end_date': end_date.isoformat(),
            'status': application.status
        }
    })

@app.route('/api/long-term/my-applications')
@login_required
def get_my_long_term_applications():
    applications = LongTermApplication.query.filter_by(
        user_id=current_user.id
    ).order_by(LongTermApplication.application_date.desc()).all()
    
    return jsonify([{
        'id': app.id,
        'reason': app.reason,
        'preferred_zone': app.preferred_zone,
        'start_date': app.start_date.isoformat(),
        'end_date': app.end_date.isoformat(),
        'status': app.status,
        'application_date': app.application_date.isoformat(),
        'admin_comment': app.admin_comment,
        'seat_assignment': {
            'seat_number': app.seat_assignment.seat.seat_number,
            'start_date': app.seat_assignment.start_date.isoformat(),
            'end_date': app.seat_assignment.end_date.isoformat()
        } if app.seat_assignment else None
    } for app in applications])

@app.route('/api/admin/pending-applications')
@login_required
def get_pending_applications():
    if not current_user.is_admin:
        return jsonify({'success': False, 'message': '权限不足'}), 403
    
    applications = LongTermApplication.query.filter_by(
        status=LongTermApplication.STATUS_PENDING
    ).order_by(LongTermApplication.application_date.asc()).all()
    
    return jsonify([{
        'id': app.id,
        'user_name': app.user.name,
        'user_student_id': app.user.student_id,
        'reason': app.reason,
        'preferred_zone': app.preferred_zone,
        'start_date': app.start_date.isoformat(),
        'end_date': app.end_date.isoformat(),
        'application_date': app.application_date.isoformat()
    } for app in applications])

@app.route('/api/admin/available-seats/<zone>')
@login_required
def get_available_seats_for_zone(zone):
    if not current_user.is_admin:
        return jsonify({'success': False, 'message': '权限不足'}), 403
    
    now = datetime.utcnow()
    
    assigned_seats = db.session.query(LongTermSeatAssignment.seat_id).filter(
        LongTermSeatAssignment.is_active == True,
        LongTermSeatAssignment.end_date > now
    ).subquery()
    
    available_seats = Seat.query.filter(
        Seat.zone == zone,
        Seat.is_active == True,
        Seat.id.notin_(assigned_seats)
    ).all()
    
    return jsonify([{
        'id': seat.id,
        'seat_number': seat.seat_number,
        'row': seat.row,
        'col': seat.col
    } for seat in available_seats])

@app.route('/api/admin/review-application/<int:application_id>', methods=['POST'])
@login_required
def review_application(application_id):
    if not current_user.is_admin:
        return jsonify({'success': False, 'message': '权限不足'}), 403
    
    application = LongTermApplication.query.get(application_id)
    if not application:
        return jsonify({'success': False, 'message': '申请不存在'}), 404
    
    if application.status != LongTermApplication.STATUS_PENDING:
        return jsonify({'success': False, 'message': '该申请已审核'}), 400
    
    data = request.get_json()
    action = data.get('action')
    admin_comment = data.get('admin_comment', '')
    seat_id = data.get('seat_id')
    
    now = datetime.utcnow()
    
    if action == 'approve':
        if not seat_id:
            return jsonify({'success': False, 'message': '请选择座位'}), 400
        
        seat = Seat.query.get(seat_id)
        if not seat:
            return jsonify({'success': False, 'message': '座位不存在'}), 404
        
        if not check_long_term_seat_availability(seat_id, application.start_date, application.end_date):
            return jsonify({'success': False, 'message': '该座位在此时间段已被分配'}), 400
        
        assignment = LongTermSeatAssignment(
            user_id=application.user_id,
            seat_id=seat_id,
            application_id=application.id,
            start_date=application.start_date,
            end_date=application.end_date,
            is_active=True
        )
        
        db.session.add(assignment)
        application.status = LongTermApplication.STATUS_APPROVED
        
    elif action == 'reject':
        application.status = LongTermApplication.STATUS_REJECTED
    else:
        return jsonify({'success': False, 'message': '无效的操作'}), 400
    
    application.admin_comment = admin_comment
    application.reviewed_by = current_user.id
    application.reviewed_at = now
    
    db.session.commit()
    
    return jsonify({
        'success': True,
        'message': '审核完成'
    })

@app.route('/api/admin/violations')
@login_required
def get_all_violations():
    if not current_user.is_admin:
        return jsonify({'success': False, 'message': '权限不足'}), 403
    
    violations = ViolationRecord.query.order_by(
        ViolationRecord.violation_time.desc()
    ).limit(100).all()
    
    return jsonify([{
        'id': v.id,
        'user_name': v.user.name,
        'user_student_id': v.user.student_id,
        'violation_type': v.violation_type,
        'violation_time': v.violation_time.isoformat(),
        'description': v.description,
        'is_cancelled': v.is_cancelled
    } for v in violations])

@app.route('/api/admin/restrictions')
@login_required
def get_active_restrictions():
    if not current_user.is_admin:
        return jsonify({'success': False, 'message': '权限不足'}), 403
    
    now = datetime.utcnow()
    restrictions = UserRestriction.query.filter(
        UserRestriction.is_active == True,
        UserRestriction.end_time > now
    ).all()
    
    return jsonify([{
        'id': r.id,
        'user_name': r.user.name,
        'user_student_id': r.user.student_id,
        'reason': r.reason,
        'start_time': r.start_time.isoformat(),
        'end_time': r.end_time.isoformat(),
        'description': r.description
    } for r in restrictions])

@app.route('/api/admin/cancel-violation/<int:violation_id>', methods=['POST'])
@login_required
def cancel_violation(violation_id):
    if not current_user.is_admin:
        return jsonify({'success': False, 'message': '权限不足'}), 403
    
    violation = ViolationRecord.query.get(violation_id)
    if not violation:
        return jsonify({'success': False, 'message': '违约记录不存在'}), 404
    
    if violation.is_cancelled:
        return jsonify({'success': False, 'message': '该记录已取消'}), 400
    
    data = request.get_json()
    reason = data.get('reason', '管理员取消')
    
    violation.is_cancelled = True
    violation.cancelled_by = current_user.id
    violation.cancelled_at = datetime.utcnow()
    violation.cancel_reason = reason
    
    db.session.commit()
    
    return jsonify({'success': True, 'message': '违约记录已取消'})

def init_db():
    with app.app_context():
        db.create_all()
        
        if User.query.count() == 0:
            admin_user = User(
                student_id='admin001',
                name='系统管理员',
                is_admin=True
            )
            admin_user.set_password('admin123')
            db.session.add(admin_user)
            
            test_users = [
                {'student_id': '2021001', 'name': '张三', 'password': '123456', 'is_graduate': True},
                {'student_id': '2021002', 'name': '李四', 'password': '123456', 'is_graduate': False},
                {'student_id': '2021003', 'name': '王五', 'password': '123456', 'is_graduate': True}
            ]
            
            for user_data in test_users:
                user = User(
                    student_id=user_data['student_id'], 
                    name=user_data['name'],
                    is_graduate_student=user_data.get('is_graduate', False)
                )
                user.set_password(user_data['password'])
                db.session.add(user)
        
        if Seat.query.count() == 0:
            zones = ['A', 'B', 'C']
            for zone in zones:
                for row in range(1, 6):
                    for col in range(1, 9):
                        seat = Seat(
                            seat_number=f'{zone}{row:02d}{col:02d}',
                            row=row,
                            col=col,
                            zone=zone
                        )
                        db.session.add(seat)
        
        db.session.commit()

if __name__ == '__main__':
    init_db()
    app.run(debug=True, host='0.0.0.0', port=5000)
