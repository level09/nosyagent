import stk.notification
from stk import Stk

from nosy import assistant, memory
from nosy.settings import Config

# Each extension is a package with init_app(app); order is precedence.
extensions = [stk.notification, memory, assistant]

app = Stk(__name__, config=Config, extensions=extensions)
