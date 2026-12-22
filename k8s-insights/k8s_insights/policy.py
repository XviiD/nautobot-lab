"""Selector and declaration helpers, deliberately not a packet verdict engine."""
from ipaddress import ip_network


def validate_selector(selector):
    if not isinstance(selector, dict) or set(selector) - {"matchLabels", "matchExpressions"}:
        raise ValueError("Expected Kubernetes LabelSelector.")
    labels = selector.get("matchLabels", {})
    if not isinstance(labels, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in labels.items()):
        raise ValueError("matchLabels requires string keys and values.")
    expressions = selector.get("matchExpressions", [])
    if not isinstance(expressions, list):
        raise ValueError("matchExpressions must be a list.")
    for expr in expressions:
        op = expr.get("operator")
        values = expr.get("values", [])
        if (not isinstance(expr.get("key"), str) or op not in ("In", "NotIn", "Exists", "DoesNotExist")
                or not isinstance(values, list) or not all(isinstance(v, str) for v in values)
                or (op in ("In", "NotIn") and not values)
                or (op in ("Exists", "DoesNotExist") and values)):
            raise ValueError("Invalid selector expression.")


def validate_rules(rules, direction):
    if not isinstance(rules, list):
        raise ValueError("Network policy rules must be a list.")
    for rule in rules:
        if not isinstance(rule, dict) or set(rule) - {direction, "ports"}:
            raise ValueError("Invalid network policy rule.")
        peers = rule.get(direction, [])
        ports = rule.get("ports", [])
        if not isinstance(peers, list) or not isinstance(ports, list):
            raise ValueError("Peers and ports must be lists.")
        for peer in peers:
            if not isinstance(peer, dict) or set(peer) - {"ipBlock", "podSelector", "namespaceSelector"}:
                raise ValueError("Invalid network policy peer.")
            if "ipBlock" in peer:
                if set(peer) != {"ipBlock"}:
                    raise ValueError("ipBlock cannot be combined with selectors.")
                block = peer["ipBlock"]
                network = ip_network(block["cidr"])
                if any(not ip_network(item).subnet_of(network) for item in block.get("except", [])):
                    raise ValueError("ipBlock exceptions must be subnets of its CIDR.")
            for key in ("podSelector", "namespaceSelector"):
                if key in peer:
                    validate_selector(peer[key])
        for item in ports:
            if not isinstance(item, dict) or set(item) - {"port", "protocol", "endPort"}:
                raise ValueError("Invalid network policy port.")
            if item.get("protocol", "TCP") not in {"TCP", "UDP", "SCTP"}:
                raise ValueError("Invalid network policy protocol.")
            port = item.get("port")
            end = item.get("endPort")
            if isinstance(port, int) and not 1 <= port <= 65535:
                raise ValueError("Invalid numeric port.")
            if port is not None and not isinstance(port, (int, str)):
                raise ValueError("Invalid port.")
            if end is not None and (not isinstance(port, int) or not isinstance(end, int) or not port <= end <= 65535):
                raise ValueError("Invalid endPort.")


def matches(selector, labels):
    """Empty selector {} matches all. Invalid data fails closed (no match)."""
    try:
        validate_selector(selector)
        if not isinstance(labels, dict):
            return False
        if any(labels.get(k) != v for k, v in selector.get("matchLabels", {}).items()):
            return False
        for expr in selector.get("matchExpressions", []):
            key, op, vals = expr["key"], expr["operator"], expr.get("values", [])
            if op == "In" and labels.get(key) not in vals:
                return False
            if op == "NotIn" and labels.get(key) in vals:
                return False
            if op == "Exists" and key not in labels:
                return False
            if op == "DoesNotExist" and key in labels:
                return False
        return True
    except (ValueError, AttributeError, TypeError, KeyError):
        return False


def types(policy):
    # Kubernetes defaults to ingress, plus egress if there are egress rules.
    return list(policy.policy_types) or (["Ingress", "Egress"] if policy.egress else ["Ingress"])


def selectors_text(selector):
    if not selector:
        return "All"
    labels = [f"{k}={v}" for k, v in selector.get("matchLabels", {}).items()]
    labels += [f"{expr['key']} {expr['operator']} {' '.join(expr.get('values', []))}".strip()
               for expr in selector.get("matchExpressions", [])]
    return " · ".join(labels) or "All"


def peer_text(peer, namespace):
    if not peer:
        return "All sources/destinations"
    if "ipBlock" in peer:
        block = peer["ipBlock"]
        return block["cidr"] + (" except " + ", ".join(block["except"]) if block.get("except") else "")
    result = []
    if "namespaceSelector" in peer:
        result.append("Namespaces: " + selectors_text(peer["namespaceSelector"]))
    else:
        result.append("Namespace: " + namespace)
    if "podSelector" in peer:
        result.append("Pods: " + selectors_text(peer["podSelector"]))
    else:
        result.append("All pods")
    return " / ".join(result)


def port_text(port):
    protocol = port.get("protocol", "TCP")
    value = port.get("port", "all")
    if port.get("endPort") is not None:
        value = f"{value}–{port['endPort']}"
    return f"{protocol}/{value}"


def peer_matches(peer, namespace, pod):
    """Match only declared selector peers, not IPBlock or packet flow."""
    if "ipBlock" in peer or pod.namespace.cluster_id != namespace.cluster_id:
        return False
    if not peer:
        return True
    if "namespaceSelector" in peer:
        if not matches(peer["namespaceSelector"],pod.namespace.labels):
            return False
    elif pod.namespace_id != namespace.pk:
        return False
    return matches(peer["podSelector"],pod.labels) if "podSelector" in peer else True


def rule_cards(policy, direction, sampled_pods=(), truncated=False):
    """Rules/peers are alternatives; samples are selector matches only."""
    rules = policy.ingress if direction == "Ingress" else policy.egress
    key = "from" if direction == "Ingress" else "to"
    result = []
    for rule in rules:
        peers = []
        for peer in rule.get(key, []) or [{}]:
            matched = None if "ipBlock" in peer or not peer else [
                pod for pod in sampled_pods if peer_matches(peer, policy.namespace, pod)]
            peers.append({"text": peer_text(peer,policy.namespace.name),
                          "sampled": matched is not None,
                          "count": len(matched) if matched is not None else 0,
                          "truncated": truncated,
                          "pods": [{"name": f"{p.namespace.name}/{p.name}", "url": p.get_absolute_url()}
                                   for p in (matched or [])[:5]]})
        result.append({"peers":peers,"ports":[port_text(port) for port in rule.get("ports", [])] or ["All ports"]})
    return result
