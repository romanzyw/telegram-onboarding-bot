class Courier < ApplicationRecord
  # Replaces the before_create/SecureRandom.hex(8) callback.
  # 24 base58 characters: allowed in a Telegram deep link (A-Z a-z 0-9 _ -, max. 64 characters,
  # "indeed_" + 24 = 31) and not guessable.
  has_secure_token :telegram_start_token, length: 24

  # ... existing validations and associations stay as they are ...
end
