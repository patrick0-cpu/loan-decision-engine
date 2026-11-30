"""The risk model's features (variant c) and the protected attributes it never uses (rule 1)."""
PROTECTED = ["person_gender", "person_age"]
FEATURES = ["person_education", "person_income", "person_home_ownership", "loan_amnt",
            "loan_intent", "loan_int_rate", "loan_percent_income", "credit_score"]
