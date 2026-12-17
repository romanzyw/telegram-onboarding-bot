class AddTelegramLinkToCouriers < ActiveRecord::Migration[7.1]
  def change
    # Safe to run whether or not the earlier AddTelegramStartTokenToCouriers migration was deployed.
    unless column_exists?(:couriers, :telegram_start_token)
      add_column :couriers, :telegram_start_token, :string
      add_index :couriers, :telegram_start_token, unique: true
    end
    add_column :couriers, :telegram_chat_id, :string
    add_column :couriers, :telegram_linked_at, :datetime
    add_index :couriers, :telegram_chat_id
  end
end
