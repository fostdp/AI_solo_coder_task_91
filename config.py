import os

basedir = os.path.abspath(os.path.dirname(__file__))

class Config:
    SECRET_KEY = os.environ.get('SECRET_KEY') or 'study-room-reservation-secret-key-2024'
    SQLALCHEMY_DATABASE_URI = os.environ.get('DATABASE_URL') or \
        'sqlite:///' + os.path.join(basedir, 'study_room.db')
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    
    # 预约时间配置
    RESERVATION_DURATION_MINUTES = 120  # 每次预约默认2小时
    SIGN_IN_GRACE_PERIOD_MINUTES = 15    # 签到宽限期15分钟
