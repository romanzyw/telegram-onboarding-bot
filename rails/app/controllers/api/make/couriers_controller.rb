# Endpoint for the Make scenario (Telegram bot) to link a registration to a Telegram chat.
#   GET   /api/make/couriers/by_token/:token                          -> minimal data for the bot
#   PATCH /api/make/couriers/by_token/:token  telegram_chat_id=12345  -> link (only once)
# Authentication: header "X-Api-Key" = Rails.application.credentials.make_api_key
module Api
  module Make
    class CouriersController < ActionController::API
      before_action :authenticate_make!
      before_action :set_courier

      def show
        render json: {
          first_name: @courier.first_name,
          plz: @courier.plz,
          source: "Indeed",
          linked: @courier.telegram_chat_id.present?
        }
      end

      def update
        chat_id = params.require(:telegram_chat_id).to_s
        if @courier.telegram_chat_id.present? && @courier.telegram_chat_id != chat_id
          # A token links exactly one Telegram account; a forwarded link cannot take over a registration.
          return render json: { error: "already_linked" }, status: :conflict
        end

        @courier.update!(telegram_chat_id: chat_id, telegram_linked_at: Time.current)
        head :no_content
      end

      private

      def authenticate_make!
        expected = Rails.application.credentials.make_api_key.to_s
        given = request.headers["X-Api-Key"].to_s
        return if expected.present? && ActiveSupport::SecurityUtils.secure_compare(given, expected)

        head :unauthorized
      end

      def set_courier
        @courier = Courier.find_by(telegram_start_token: params[:token].to_s)
        head :not_found unless @courier
      end
    end
  end
end
