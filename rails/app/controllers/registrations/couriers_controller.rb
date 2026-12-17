module Registrations
  class CouriersController < ApplicationController
    def new
      @courier = Courier.new
    end

    def create
      @courier = Courier.new(courier_params)
      if @courier.save
        # Signed, expiring ID instead of the plain database ID. With Courier.find(params[:id]) anyone
        # could open /registrations/couriers/1/success, /2/success, ... and read every courier's
        # Telegram start token.
        signed = @courier.signed_id(purpose: :registration_success, expires_in: 2.hours)
        redirect_to success_registrations_courier_path(signed)
      else
        render :new, status: :unprocessable_entity
      end
    end

    def success
      @courier = Courier.find_signed!(params[:id], purpose: :registration_success)
    rescue ActiveSupport::MessageVerifier::InvalidSignature, ActiveRecord::RecordNotFound
      redirect_to new_registrations_courier_path,
                  alert: "Dieser Link ist abgelaufen. Bitte melden Sie sich bei uns, falls Sie Hilfe brauchen."
    end

    private

    def courier_params
      params.require(:courier).permit(:first_name, :last_name, :email, :phone, :plz)
    end
  end
end
