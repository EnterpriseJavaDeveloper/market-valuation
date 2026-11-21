from dataclasses import dataclass
from app.shared.database import db


@dataclass
class Coefficients(db.Model):

    id = db.Column(db.Integer, primary_key=True)
    treasury = db.Column(db.Float)
    intercept = db.Column(db.Float)
    earnings = db.Column(db.Float)
    dividend = db.Column(db.Float)
    name = db.Column(db.String)
    create_date = db.Column(db.DateTime)
    # Which valuation model these coefficients belong to (see app/services/valuation_models.py).
    model = db.Column(db.String, nullable=False, default='linear')

    def __init__(self, name, intercept, treasury, earnings, dividend, create_date, model='linear'):
        self.name = name
        self.intercept = intercept
        self.treasury = treasury
        self.earnings = earnings
        self.dividend = dividend
        self.create_date = create_date
        self.model = model
