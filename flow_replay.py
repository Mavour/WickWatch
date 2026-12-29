"""Offline walk-forward. No entry filters are installed in the worker."""
from concurrent.futures import ProcessPoolExecutor
from functools import partial

from atr_guard import wilder
from crt_audit import Trial
from order_flow import snapshot, training_threshold
from walk_forward import UNIVERSE, report, run

POLICIES = ("baseline","flow","atr","flow+atr")


class FlowTrial(Trial):
    def calibrate(self,bars,left,right):
        self.threshold = training_threshold(bars,left,right) if "flow" in self.policy else None

    def accept(self,key,symbol,now,bars,d):
        s = d.setup
        passed = True
        if "flow" in self.policy:
            passed = snapshot(bars,now,d,self.threshold)["status"]=="SUPPORT"
        if "atr" in self.policy:
            atr = wilder(bars,14)
            passed = passed and bool(atr) and abs(s.quote-s.stop)>=atr[-1]>0
        if not passed:
            self.blocked.add(key)
        return passed


if __name__=="__main__":
    replay = partial(run,policies=POLICIES,make_trial=FlowTrial,prefix="flow")
    with ProcessPoolExecutor(4) as pool:
        for symbol in pool.map(replay,UNIVERSE):
            print(symbol,flush=True)
    report(policies=POLICIES,prefix="flow",output="CRT_FLOW")
