from datetime import datetime, timedelta
from flask_login import UserMixin
from werkzeug.security import generate_password_hash, check_password_hash
from extensions import db

class User(UserMixin, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    student_id = db.Column(db.String(20), unique=True, nullable=False)
    name = db.Column(db.String(100), nullable=False)
    password_hash = db.Column(db.String(200), nullable=False)
    email = db.Column(db.String(100))
    is_admin = db.Column(db.Boolean, default=False)
    is_graduate_student = db.Column(db.Boolean, default=False)
    reservations = db.relationship('Reservation', backref='user', lazy='dynamic')
    long_term_applications = db.relationship('LongTermApplication', backref='user', lazy='dynamic', foreign_keys='LongTermApplication.user_id')
    violations = db.relationship('ViolationRecord', backref='user', lazy='dynamic', foreign_keys='ViolationRecord.user_id')
    long_term_seat = db.relationship('LongTermSeatAssignment', backref='user', uselist=False, lazy='joined', foreign_keys='LongTermSeatAssignment.user_id')

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)
    
    def is_restricted(self):
        now = datetime.utcnow()
        restrictions = UserRestriction.query.filter(
            UserRestriction.user_id == self.id,
            UserRestriction.end_time > now,
            UserRestriction.is_active == True
        ).first()
        return restrictions is not None
    
    def get_active_restriction(self):
        now = datetime.utcnow()
        return UserRestriction.query.filter(
            UserRestriction.user_id == self.id,
            UserRestriction.end_time > now,
            UserRestriction.is_active == True
        ).first()
    
    def get_consecutive_no_shows(self):
        from sqlalchemy import desc
        violations = ViolationRecord.query.filter_by(
            user_id=self.id,
            violation_type='no_show'
        ).order_by(desc(ViolationRecord.violation_time)).all()
        
        consecutive = 0
        for violation in violations:
            if violation.is_cancelled:
                break
            consecutive += 1
            if consecutive >= 3:
                break
        
        return consecutive

class Seat(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    seat_number = db.Column(db.String(10), unique=True, nullable=False)
    row = db.Column(db.Integer, nullable=False)
    col = db.Column(db.Integer, nullable=False)
    zone = db.Column(db.String(20), default='A')
    is_active = db.Column(db.Boolean, default=True)
    reservations = db.relationship('Reservation', backref='seat', lazy='dynamic')

    def is_available(self, start_time, end_time):
        if not self.is_active:
            return False
        conflicts = Reservation.query.filter(
            Reservation.seat_id == self.id,
            Reservation.status.in_(['pending', 'confirmed', 'checked_in']),
            Reservation.start_time < end_time,
            Reservation.end_time > start_time
        ).first()
        return conflicts is None

class Reservation(db.Model):
    STATUS_PENDING = 'pending'
    STATUS_CONFIRMED = 'confirmed'
    STATUS_CHECKED_IN = 'checked_in'
    STATUS_CANCELLED = 'cancelled'
    STATUS_EXPIRED = 'expired'
    STATUS_COMPLETED = 'completed'

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    seat_id = db.Column(db.Integer, db.ForeignKey('seat.id'), nullable=False)
    start_time = db.Column(db.DateTime, nullable=False)
    end_time = db.Column(db.DateTime, nullable=False)
    status = db.Column(db.String(20), default=STATUS_PENDING, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    qr_code = db.Column(db.String(200))
    check_ins = db.relationship('CheckIn', backref='reservation', lazy='dynamic')

    def can_check_in(self):
        if self.status not in [self.STATUS_CONFIRMED, self.STATUS_PENDING]:
            return False
        now = datetime.utcnow()
        from config import Config
        grace_period = Config.SIGN_IN_GRACE_PERIOD_MINUTES
        return (self.start_time <= now <= self.start_time + 
                db.func.datetime(self.start_time, f'+{grace_period} minutes'))

    def is_overdue(self):
        if self.status not in [self.STATUS_CONFIRMED, self.STATUS_PENDING]:
            return False
        now = datetime.utcnow()
        from config import Config
        grace_period = Config.SIGN_IN_GRACE_PERIOD_MINUTES
        deadline = self.start_time + db.func.datetime(self.start_time, f'+{grace_period} minutes')
        return now > deadline

class CheckIn(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    reservation_id = db.Column(db.Integer, db.ForeignKey('reservation.id'), nullable=False)
    check_in_time = db.Column(db.DateTime, default=datetime.utcnow)
    check_out_time = db.Column(db.DateTime)
    is_valid = db.Column(db.Boolean, default=True)

class LongTermApplication(db.Model):
    STATUS_PENDING = 'pending'
    STATUS_APPROVED = 'approved'
    STATUS_REJECTED = 'rejected'
    STATUS_CANCELLED = 'cancelled'
    
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    reason = db.Column(db.Text, nullable=False)
    preferred_zone = db.Column(db.String(10))
    application_date = db.Column(db.DateTime, default=datetime.utcnow)
    start_date = db.Column(db.DateTime, nullable=False)
    end_date = db.Column(db.DateTime, nullable=False)
    status = db.Column(db.String(20), default=STATUS_PENDING, nullable=False)
    admin_comment = db.Column(db.Text)
    reviewed_by = db.Column(db.Integer, db.ForeignKey('user.id'))
    reviewed_at = db.Column(db.DateTime)
    
    seat_assignment = db.relationship('LongTermSeatAssignment', backref='application', uselist=False, lazy='joined')
    reviewer = db.relationship('User', foreign_keys=[reviewed_by], backref='reviewed_applications', lazy='joined')

class LongTermSeatAssignment(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    seat_id = db.Column(db.Integer, db.ForeignKey('seat.id'), nullable=False)
    application_id = db.Column(db.Integer, db.ForeignKey('long_term_application.id'))
    start_date = db.Column(db.DateTime, nullable=False)
    end_date = db.Column(db.DateTime, nullable=False)
    is_active = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    
    seat = db.relationship('Seat', backref='long_term_assignments', lazy='joined')
    
    def is_current(self):
        now = datetime.utcnow()
        return self.is_active and self.start_date <= now <= self.end_date

class ViolationRecord(db.Model):
    TYPE_NO_SHOW = 'no_show'
    TYPE_LATE_CHECKIN = 'late_checkin'
    TYPE_EARLY_LEAVE = 'early_leave'
    TYPE_CANCEL_LATE = 'cancel_late'
    
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    reservation_id = db.Column(db.Integer, db.ForeignKey('reservation.id'))
    violation_type = db.Column(db.String(30), nullable=False)
    violation_time = db.Column(db.DateTime, default=datetime.utcnow)
    description = db.Column(db.Text)
    is_cancelled = db.Column(db.Boolean, default=False)
    cancelled_by = db.Column(db.Integer, db.ForeignKey('user.id'))
    cancelled_at = db.Column(db.DateTime)
    cancel_reason = db.Column(db.Text)
    
    canceller = db.relationship('User', foreign_keys=[cancelled_by], backref='cancelled_violations', lazy='joined')

class UserRestriction(db.Model):
    REASON_CONSECUTIVE_NO_SHOW = 'consecutive_no_show'
    REASON_ADMIN_PENALTY = 'admin_penalty'
    
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    reason = db.Column(db.String(50), nullable=False)
    start_time = db.Column(db.DateTime, default=datetime.utcnow)
    end_time = db.Column(db.DateTime, nullable=False)
    is_active = db.Column(db.Boolean, default=True)
    created_by = db.Column(db.Integer, db.ForeignKey('user.id'))
    description = db.Column(db.Text)
    
    @classmethod
    def create_for_consecutive_no_shows(cls, user_id, days=7):
        now = datetime.utcnow()
        restriction = cls(
            user_id=user_id,
            reason=cls.REASON_CONSECUTIVE_NO_SHOW,
            start_time=now,
            end_time=now + timedelta(days=days),
            description=f'连续3次预约未签到，限制预约{days}天'
        )
        db.session.add(restriction)
        db.session.commit()
        return restriction
