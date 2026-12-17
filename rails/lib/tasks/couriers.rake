namespace :couriers do
  desc "Give existing couriers a Telegram start token (run once after the migration)"
  task backfill_telegram_tokens: :environment do
    Courier.where(telegram_start_token: nil).find_each(&:regenerate_telegram_start_token)
  end
end
