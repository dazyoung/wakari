"""SPARQL from many threads at once must not break the parser (pyparsing first-parse race)."""

import subprocess
import sys
import textwrap


def test_concurrent_aggregate_queries_in_a_fresh_process():
    code = textwrap.dedent("""
        import threading
        from rdflib import Graph
        from wakari.rdfstore import QUERY_LOCK, LockedDataset
        errors = []
        Q = "SELECT ?p (COUNT(?d) AS ?c) WHERE { ?d <x:m> ?p OPTIONAL { ?p <x:n> ?n } } GROUP BY ?p ORDER BY DESC(?c)"
        def run():
            try:
                list(LockedDataset(default_union=True).query(Q))
            except Exception as e:
                errors.append(repr(e))
        threads = [threading.Thread(target=run) for _ in range(16)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        run()
        print(len(errors), errors[:1])
    """)
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr
    assert out.stdout.startswith("0 "), out.stdout
