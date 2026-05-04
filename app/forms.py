from flask_wtf import FlaskForm
from wtforms import StringField, PasswordField, SubmitField, SelectField, TextAreaField, IntegerField, BooleanField
from wtforms.validators import DataRequired, Email, EqualTo, Length, ValidationError
from app.models import User

class RegistrationForm(FlaskForm):
    username = StringField('Username', validators=[
        DataRequired(),
        Length(min=3, max=80)
    ])
    email = StringField('Email', validators=[
        DataRequired(),
        Email()
    ])
    password = PasswordField('Password', validators=[
        DataRequired(),
        Length(min=6)
    ])
    confirm_password = PasswordField('Confirm Password', validators=[
        DataRequired(),
        EqualTo('password')
    ])
    submit = SubmitField('Register')
    
    def validate_username(self, field):
        if User.query.filter_by(username=field.data).first():
            raise ValidationError('Username already taken')
    
    def validate_email(self, field):
        if User.query.filter_by(email=field.data).first():
            raise ValidationError('Email already registered')

class LoginForm(FlaskForm):
    email = StringField('Email', validators=[
        DataRequired(),
        Email()
    ])
    password = PasswordField('Password', validators=[DataRequired()])
    submit = SubmitField('Login')

class BlogPostForm(FlaskForm):
    title = StringField('Title', validators=[
        DataRequired(),
        Length(min=5, max=255)
    ])
    category = SelectField('Category', choices=[
        ('Trading', 'Trading Strategies'),
        ('Analysis', 'Market Analysis'),
        ('Tips', 'Tips & Tricks'),
        ('Market', 'Market News'),
        ('Education', 'Education')
    ], validators=[DataRequired()])
    author = StringField('Author Name', validators=[
        DataRequired(),
        Length(min=3, max=120)
    ])
    excerpt = TextAreaField('Excerpt', validators=[
        DataRequired(),
        Length(min=20, max=500)
    ], render_kw={"rows": 3, "placeholder": "Brief summary of the blog post"})
    content = TextAreaField('Full Content', validators=[
        DataRequired(),
        Length(min=100)
    ], render_kw={"rows": 10, "placeholder": "Full blog post content"})
    read_time = IntegerField('Estimated Read Time (minutes)', default=5, validators=[DataRequired()])
    featured = BooleanField('Featured Post?')
    submit = SubmitField('Save Post')
