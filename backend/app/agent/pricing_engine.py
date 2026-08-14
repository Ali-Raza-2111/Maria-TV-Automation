"""Deterministic Pricing Engine for The Hangmaster."""

def calculate_quote(tv_sizes: list[int], needs_bracket: bool, add_ons: list[str] = None) -> tuple[float, str]:
    """Calculates exact pricing based on Hangmaster rules.
    
    Returns a tuple of (total_price, breakdown_string).
    """
    if not tv_sizes:
        raise ValueError("No TVs provided")

    add_ons = add_ons or []
    subtotal = 0.0
    breakdown = []

    # TV Installation Bands
    for size in tv_sizes:
        if size <= 64:
            cost = 199.0
        elif 65 <= size <= 89:
            cost = 299.0
        else: # >= 90
            cost = 599.0
        
        subtotal += cost
        breakdown.append(f"{size}\" TV Installation: ${cost:.2f}")

    # Discount for 2+ TVs
    install_total = subtotal
    if len(tv_sizes) >= 2:
        install_total = subtotal * 0.90
        breakdown.append(f"Multi-TV Discount (10% off install): -${(subtotal - install_total):.2f}")

    # Brackets
    bracket_total = 0.0
    if needs_bracket:
        for size in tv_sizes:
            b_cost = 110.0 if size <= 85 else 195.0
            bracket_total += b_cost
            breakdown.append(f"Bracket for {size}\" TV: ${b_cost:.2f}")

    # Add-ons
    addons_total = 0.0
    for addon in add_ons:
        if "soundbar" in addon.lower():
            addons_total += 50.0
            breakdown.append("Soundbar Installation: $50.00")

    total = install_total + bracket_total + addons_total

    # Minimum Callout Fee
    if len(tv_sizes) == 1 and total < 75.0: # Technically impossible with minimum install being $199, but added for safety
        total = 145.0
        breakdown.append("Minimum Callout Fee applied to reach $145.00")

    breakdown_str = "\n".join(breakdown) + f"\n\nTotal Estimate: ${total:.2f} (GST Included)"
    
    return total, breakdown_str
