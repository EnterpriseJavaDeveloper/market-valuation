from marshmallow import Schema, fields, post_load
from app.models.Earnings import Earnings


class EarningsSchema(Schema):
    id = fields.Integer()
    calculated_earnings = fields.Float()
    calculated_price = fields.Float()
    future_earnings = fields.Float()
    blended_earnings = fields.Float()
    max_earnings = fields.Float()
    future_price = fields.Float()
    blended_price = fields.Float()
    max_price = fields.Float()
    treasury_yield = fields.Float()
    dividend = fields.Float()
    current_price = fields.Float()
    event_time = fields.String()
    model = fields.String()
    # True for a row valued on request for a month not saved yet (not stored).
    provisional = fields.Function(lambda row: getattr(row, 'provisional', False), dump_only=True)

    @post_load
    def make_earnings(self, data, **kwargs):
        return Earnings(**data)
