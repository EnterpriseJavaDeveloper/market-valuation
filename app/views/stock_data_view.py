from flask import request
from flask.views import MethodView
from app.services.FairMarketValueService import FairMarketValueService
from app.services.MarketValueService import MarketValueService
from app.services.ShillerDataService import ShillerDataService
from app.services.valuation_models import get_model
from app.schemas.coefficients_schema import CoefficientsSchema
from flask_cors import cross_origin
import collections
import json
from datetime import datetime

coefficients_schema = CoefficientsSchema(many=False)


class StockDataView(MethodView):
    @cross_origin()
    def get(self):
        model = get_model(request.args.get('model'))
        dictionary = collections.OrderedDict()
        dictionary['model'] = model.name
        dictionary['stock_valuation'] = FairMarketValueService.calculate_fair_market_value(model.name)
        dictionary['market_data'] = MarketValueService.download_market_values().to_dict()
        dictionary['equation_coefficients'] = coefficients_schema.dump(ShillerDataService.coefficients(model.name))
        dictionary['timestamp'] = datetime.now().strftime("%m/%d/%Y, %H:%M:%S")
        return json.dumps(dictionary, indent=4)
